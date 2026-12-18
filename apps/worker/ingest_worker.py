import asyncio
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from apps.api.core.aws import get_queue_url, get_s3_client, get_sqs_client
from apps.api.core.config import Settings, get_settings
from apps.api.engines.focus_duckdb import FocusDuckDBEngine, FocusSummary


class FocusIngestionWorker:
    def __init__(
        self,
        db: AsyncDatabase[dict[str, Any]],
        settings: Settings,
    ) -> None:
        self._db = db
        self._settings = settings
        self._s3 = get_s3_client(settings)
        self._sqs = get_sqs_client(settings)
        self._queue_url: str | None = None

    def _resolve_queue_url(self) -> str:
        if self._queue_url is None:
            self._queue_url = get_queue_url(self._sqs, self._settings.sqs_ingest_queue)
        return self._queue_url

    def _receive_one(
        self,
        wait_time_seconds: int,
        visibility_timeout: int | None,
    ) -> dict[str, Any] | None:
        kwargs: dict[str, Any] = {
            "QueueUrl": self._resolve_queue_url(),
            "MaxNumberOfMessages": 1,
            "WaitTimeSeconds": wait_time_seconds,
        }
        if visibility_timeout is not None:
            kwargs["VisibilityTimeout"] = visibility_timeout
        response: dict[str, Any] = self._sqs.receive_message(**kwargs)
        messages: list[dict[str, Any]] = list(response.get("Messages", []))
        return messages[0] if messages else None

    def _delete_message(self, receipt_handle: str) -> None:
        self._sqs.delete_message(
            QueueUrl=self._resolve_queue_url(),
            ReceiptHandle=receipt_handle,
        )

    def _download_and_analyze(self, bucket: str, key: str) -> FocusSummary:
        obj = self._s3.get_object(Bucket=bucket, Key=key)
        payload: bytes = obj["Body"].read()
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".parquet", delete=False) as tmp:
                tmp.write(payload)
                tmp_path = Path(tmp.name)
            engine = FocusDuckDBEngine(
                memory_limit=self._settings.duckdb_memory_limit,
                threads=self._settings.duckdb_threads,
            )
            return engine.analyze_parquet(tmp_path)
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    async def process_once(
        self,
        wait_time_seconds: int = 1,
        visibility_timeout: int | None = None,
    ) -> bool:
        message = await asyncio.to_thread(
            self._receive_one,
            wait_time_seconds,
            visibility_timeout,
        )
        if message is None:
            return False

        receipt_handle = str(message["ReceiptHandle"])
        body: dict[str, Any] = json.loads(str(message["Body"]))
        job_id = str(body["job_id"])
        s3_bucket = str(body["s3_bucket"])
        s3_key = str(body["s3_key"])

        jobs = self._db["ingestion_jobs"]
        existing = await jobs.find_one({"job_id": job_id})
        if existing is not None and existing.get("status") == "completed":
            await asyncio.to_thread(self._delete_message, receipt_handle)
            return True

        await jobs.update_one(
            {"job_id": job_id},
            {
                "$set": {"status": "processing", "updated_at": datetime.now(UTC)},
                "$inc": {"attempts": 1},
            },
        )

        try:
            summary = await asyncio.to_thread(self._download_and_analyze, s3_bucket, s3_key)
        except Exception as exc:
            await jobs.update_one(
                {"job_id": job_id},
                {
                    "$set": {
                        "status": "failed",
                        "last_error": str(exc),
                        "updated_at": datetime.now(UTC),
                    }
                },
            )
            # Intentionally do NOT delete SQS message so maxReceiveCount=3 redrives to DLQ
            return True

        await jobs.update_one(
            {"job_id": job_id},
            {
                "$set": {
                    "status": "completed",
                    "last_error": None,
                    "summary": summary.model_dump(mode="json"),
                    "updated_at": datetime.now(UTC),
                }
            },
        )
        await asyncio.to_thread(self._delete_message, receipt_handle)
        return True

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        while stop_event is None or not stop_event.is_set():
            processed = await self.process_once(wait_time_seconds=5)
            if not processed:
                await asyncio.sleep(0.5)


async def _main() -> None:
    settings = get_settings()
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.mongo_uri)
    try:
        worker = FocusIngestionWorker(db=client["shiftleft_finops"], settings=settings)
        await worker.run_forever()
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(_main())
