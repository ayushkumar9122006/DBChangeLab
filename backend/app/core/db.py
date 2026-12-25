"""Internal metadata database access (DBChangeLab's own PostgreSQL).

This module is *only* for the internal database. External customer databases are
reached exclusively through the connectors package.

Every application connection assumes ``settings.database_app_role`` (``SET ROLE``),
a non-owner role, so that PostgreSQL row-level security applies as a second line
of tenant isolation behind the service-layer checks.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class Database:
    def __init__(self, settings: Settings) -> None:
        role = settings.database_app_role
        if role and not _IDENT.match(role):
            raise ValueError("database_app_role must be a simple lower-case identifier")
        self.engine: AsyncEngine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_pre_ping=True,
            connect_args={
                "server_settings": {
                    "application_name": settings.service_name,
                    "statement_timeout": str(settings.database_statement_timeout_ms),
                }
            },
        )
        if role:

            @event.listens_for(self.engine.sync_engine, "connect")
            def _assume_app_role(dbapi_connection: Any, _record: Any) -> None:
                cursor = dbapi_connection.cursor()
                cursor.execute(f'SET ROLE "{role}"')
                cursor.close()

        self.sessionmaker = async_sessionmaker(
            self.engine, expire_on_commit=False, info={"settings": settings}
        )

    async def dispose(self) -> None:
        await self.engine.dispose()

    async def session(self) -> AsyncIterator[AsyncSession]:
        """One transaction per unit of work; commits on success, rolls back on error."""
        async with self.sessionmaker() as session, session.begin():
            yield session


async def set_tenant_context(
    session: AsyncSession,
    *,
    user_id: uuid.UUID | None = None,
    org_id: uuid.UUID | None = None,
) -> None:
    """Set transaction-local GUCs consumed by row-level security policies.

    ``set_config(..., true)`` scopes the values to the current transaction, so they
    can never leak to another request through the connection pool.
    """
    params: dict[str, str] = {}
    clauses: list[str] = []
    if user_id is not None:
        clauses.append("set_config('app.current_user_id', :uid, true)")
        params["uid"] = str(user_id)
    if org_id is not None:
        clauses.append("set_config('app.current_org_id', :oid, true)")
        params["oid"] = str(org_id)
    if clauses:
        await session.execute(text("SELECT " + ", ".join(clauses)), params)
