"""FastAPI application factory (the ``api`` process role)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app import __version__
from app.api.content_type import JsonContentTypeMiddleware
from app.api.errors import install_error_handlers
from app.api.health import router as health_router
from app.api.router import api_v1
from app.connections.runner import ConnectorRuntime
from app.core.config import INSECURE_DEV_KEK, Settings, get_settings
from app.core.db import Database
from app.core.ratelimit import MemoryRateLimiter, RateLimiter, RedisRateLimiter
from app.observability.logging import configure_logging, get_logger
from app.observability.middleware import RequestContextMiddleware
from app.observability.telemetry import configure_tracing
from app.vault.crypto import provider_from_settings
from app.vault.service import Vault

log = get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database = Database(settings)
        limiter: RateLimiter = (
            RedisRateLimiter(Redis.from_url(settings.redis_url.get_secret_value()))
            if settings.rate_limit_backend == "redis"
            else MemoryRateLimiter()
        )
        runtime = ConnectorRuntime(settings)
        app.state.database = database
        app.state.rate_limiter = limiter
        app.state.connector_runtime = runtime
        app.state.vault = Vault(
            provider_from_settings(
                settings.secrets_kek.get_secret_value() if settings.secrets_kek else None,
                settings.secrets_kek_id,
                settings.secrets_previous_keks.get_secret_value()
                if settings.secrets_previous_keks
                else None,
            )
        )
        adapters = {r.id: r.status for r in runtime.registry.all()}
        log.info(
            "startup",
            environment=settings.environment,
            version=__version__,
            adapters=adapters,
            secret_storage=app.state.vault.configured,
        )
        if settings.secrets_kek and settings.secrets_kek.get_secret_value() == INSECURE_DEV_KEK:
            log.warning(
                "insecure_development_kek",
                detail="DBCL_SECRETS_KEK is the "
                "well-known development key; never use it outside local development",
            )
        try:
            yield
        finally:
            runtime.shutdown()
            await limiter.close()
            await database.dispose()
            log.info("shutdown")

    docs_enabled = settings.environment != "production"
    app = FastAPI(
        title="DBChangeLab API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs" if docs_enabled else None,
        redoc_url="/api/redoc" if docs_enabled else None,
        openapi_url="/api/openapi.json" if docs_enabled else None,
    )
    app.state.settings = settings
    install_error_handlers(app)
    app.add_middleware(JsonContentTypeMiddleware)
    if settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
            allow_headers=["content-type", settings.csrf_header_name, "x-request-id"],
        )
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    app.include_router(api_v1)
    configure_tracing(app, settings)
    return app
