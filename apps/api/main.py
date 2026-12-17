from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import duckdb
from fastapi import FastAPI
from pymongo import AsyncMongoClient

from apps.api.core.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings = get_settings()
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.mongo_uri)
    app.state.settings = settings
    app.state.mongo_client = client
    app.state.db = client["shiftleft_finops"]
    yield
    await client.close()


app = FastAPI(title="Shift-Left Cloud & AI FinOps API", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    settings = app.state.settings
    await app.state.db.command("ping")
    with duckdb.connect(
        ":memory:",
        config={
            "memory_limit": settings.duckdb_memory_limit,
            "threads": str(settings.duckdb_threads),
        },
    ) as con:
        row = con.execute("SELECT version()").fetchone()
    return {
        "status": "ok",
        "mongo": "connected",
        "duckdb": str(row[0]) if row else "unknown",
    }
