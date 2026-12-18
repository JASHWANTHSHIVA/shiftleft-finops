from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import duckdb
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pymongo import AsyncMongoClient

from apps.api.core.config import get_settings
from apps.api.core.telemetry import configure_telemetry
from apps.api.engines.azure_pricing import AzurePricingClient
from apps.api.routes.agent import router as agent_router
from apps.api.routes.dashboard import router as dashboard_router
from apps.api.routes.finops import router as finops_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings = get_settings()
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.mongo_uri)
    db = client["shiftleft_finops"]

    pricing_client = AzurePricingClient(db=db)
    await pricing_client.ensure_indexes()
    await db["ingestion_jobs"].create_index("idempotency_key", unique=True)

    app.state.settings = settings
    app.state.mongo_client = client
    app.state.db = db
    app.state.pricing_client = pricing_client
    app.state.agent_model = settings.llm_model
    yield
    await client.close()


_boot_settings = get_settings()
app = FastAPI(title="Shift-Left Cloud & AI FinOps API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_boot_settings.cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(finops_router)
app.include_router(agent_router)
app.include_router(dashboard_router)
configure_telemetry(app=app, settings=_boot_settings)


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
