"""Request-scoped dependencies shared by all modules."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import Database
from app.core.ratelimit import RateLimiter


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


def get_rate_limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """One database transaction per request.

    Committed when the endpoint returns normally, rolled back on any exception.
    Used with ``scope="function"`` (see ``DbSession``) so the commit happens *before*
    the response is sent: a client never sees success for a write that then fails
    to commit.
    """
    database: Database = request.app.state.database
    async for session in database.session():
        yield session


@dataclass(frozen=True)
class RequestMeta:
    ip_address: str | None
    user_agent: str | None
    request_id: str | None


def get_request_meta(request: Request) -> RequestMeta:
    return RequestMeta(
        ip_address=request.client.host if request.client else None,
        user_agent=(request.headers.get("user-agent") or "")[:512] or None,
        request_id=getattr(request.state, "request_id", None),
    )


DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
DatabaseDep = Annotated[Database, Depends(get_database)]
RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
RequestMetaDep = Annotated[RequestMeta, Depends(get_request_meta)]
