"""Liveness and readiness probes (unauthenticated, no sensitive detail)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.config import Settings
from app.core.db import Database

router = APIRouter(tags=["health"])


@router.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> JSONResponse:
    database: Database = request.app.state.database
    settings: Settings = request.app.state.settings
    checks: dict[str, str] = {}

    async def check_db() -> None:
        async with database.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def check_redis() -> None:
        client = Redis.from_url(settings.redis_url.get_secret_value(), socket_timeout=2)
        try:
            await client.ping()
        finally:
            await client.aclose()

    for name, fn in (("database", check_db), ("redis", check_redis)):
        try:
            await asyncio.wait_for(fn(), timeout=3)
            checks[name] = "ok"
        except Exception:
            checks[name] = "unavailable"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        {"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503
    )
