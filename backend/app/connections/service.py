"""Connection management. Secrets are encrypted at rest and never returned."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from dbchangelab_connectors.sdk.adapter import Adapter, ConnectionTestResult
from dbchangelab_connectors.sdk.capabilities import CAPABILITY_CATALOG, CapabilityProfile
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import ConfigurationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.connections.models import ConnectionSecret, DatabaseConnection, EnvironmentClass
from app.connections.runner import ConnectorRuntime
from app.connections.schemas import CapabilityOut, ConnectionTestOut
from app.core.errors import Conflict, InvalidInput, NotFound
from app.core.quotas import enforce_quota
from app.vault.crypto import DecryptionError
from app.vault.service import SealedSecret, Vault


def resolve_adapter(runtime: ConnectorRuntime, adapter_id: str) -> Adapter:
    registration = runtime.registry.get(adapter_id)
    if registration is None:
        raise InvalidInput(f"Unknown adapter '{adapter_id}'.")
    if registration.adapter is None:
        raise InvalidInput(f"Adapter '{adapter_id}' is unavailable: {registration.reason}")
    disabled = runtime.disabled_reason(adapter_id)
    if disabled:
        raise InvalidInput(disabled)
    return registration.adapter


def build_config(
    adapter: Adapter, public: dict[str, Any], secrets: dict[str, str | None]
) -> ConnectionConfig:
    try:
        return adapter.parse_config(public, secrets)
    except ConfigurationError as exc:
        raise InvalidInput(exc.message) from None


async def list_connections(
    db: AsyncSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    *,
    limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[DatabaseConnection], uuid.UUID | None]:
    stmt = select(DatabaseConnection).where(
        DatabaseConnection.org_id == org_id, DatabaseConnection.project_id == project_id
    )
    if cursor is not None:
        stmt = stmt.where(DatabaseConnection.id > cursor)
    rows = list((await db.scalars(stmt.order_by(DatabaseConnection.id).limit(limit + 1))).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return rows[:limit], next_cursor


async def get_connection(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, connection_id: uuid.UUID
) -> DatabaseConnection:
    conn = await db.scalar(
        select(DatabaseConnection).where(
            DatabaseConnection.id == connection_id,
            DatabaseConnection.org_id == org_id,
            DatabaseConnection.project_id == project_id,
        )
    )
    if conn is None:
        raise NotFound("Connection not found.")
    return conn


async def _store_secrets(
    db: AsyncSession, vault: Vault, conn: DatabaseConnection, secrets: dict[str, str]
) -> None:
    existing = await db.get(ConnectionSecret, conn.id)
    if not secrets:
        if existing is not None:
            await db.delete(existing)
        conn.secret_fields = []
        return
    sealed = await vault.encrypt(db, conn.org_id, conn.id, secrets)
    if existing is None:
        db.add(
            ConnectionSecret(
                connection_id=conn.id,
                org_id=conn.org_id,
                data_key_id=sealed.data_key_id,
                ciphertext=sealed.ciphertext,
            )
        )
    else:
        existing.data_key_id = sealed.data_key_id
        existing.ciphertext = sealed.ciphertext
    conn.secret_fields = sorted(secrets)


async def load_secrets(db: AsyncSession, vault: Vault, conn: DatabaseConnection) -> dict[str, str]:
    record = await db.get(ConnectionSecret, conn.id)
    if record is None:
        return {}
    try:
        return await vault.decrypt(
            db, conn.org_id, conn.id, SealedSecret(record.data_key_id, record.ciphertext)
        )
    except DecryptionError:
        raise InvalidInput(
            "Stored credentials could not be decrypted (key not configured or data "
            "tampered with). Re-enter the credentials."
        ) from None


async def create_connection(
    db: AsyncSession,
    vault: Vault,
    runtime: ConnectorRuntime,
    *,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    name: str,
    adapter_id: str,
    environment: EnvironmentClass,
    config: dict[str, Any],
    secrets: dict[str, str],
    created_by: uuid.UUID,
) -> DatabaseConnection:
    adapter = resolve_adapter(runtime, adapter_id)
    public, clean_secrets = build_config(adapter, config, dict(secrets)).split()
    if clean_secrets:
        vault.require_configured()
    await enforce_quota(
        db, "quota_connections_per_org", org_id, DatabaseConnection.id,
        DatabaseConnection.org_id == org_id,
    )  # fmt: skip
    conn = DatabaseConnection(
        org_id=org_id,
        project_id=project_id,
        name=name,
        adapter_id=adapter_id,
        environment=environment.value,
        config=public,
        secret_fields=[],
        created_by=created_by,
    )
    try:
        async with db.begin_nested():
            db.add(conn)
            await db.flush()
    except IntegrityError:
        raise Conflict("A connection with this name already exists in the project.") from None
    await _store_secrets(db, vault, conn, clean_secrets)
    await db.flush()
    return conn


async def update_connection(
    db: AsyncSession,
    vault: Vault,
    runtime: ConnectorRuntime,
    conn: DatabaseConnection,
    *,
    name: str | None,
    environment: EnvironmentClass | None,
    config: dict[str, Any] | None,
    secrets: dict[str, str | None] | None,
) -> dict[str, Any]:
    """Apply changes; returns a description of what changed (names only, no values)."""
    changes: dict[str, Any] = {}
    if name is not None and name != conn.name:
        changes["name"] = {"from": conn.name, "to": name}
        conn.name = name
    if environment is not None and environment.value != conn.environment:
        changes["environment"] = {"from": conn.environment, "to": environment.value}
        conn.environment = environment.value
    if config is not None or secrets is not None:
        adapter = resolve_adapter(runtime, conn.adapter_id)
        current = await load_secrets(db, vault, conn)
        new_public = config if config is not None else dict(conn.config)
        merged: dict[str, str | None] = dict(current)
        for key, value in (secrets or {}).items():
            merged[key] = value
        target_changed = config is not None and _normalised(adapter, config) != conn.config
        if target_changed:
            # Never send stored credentials to a new destination: the caller must
            # re-enter every stored secret together with the new configuration.
            missing = sorted(k for k in current if (secrets or {}).get(k) is None)
            if missing:
                raise InvalidInput(
                    "Changing the connection settings requires re-entering the stored "
                    f"secrets: {', '.join(missing)}."
                )
        public, clean = build_config(adapter, new_public, merged).split()
        if public != conn.config:
            changes["config"] = sorted(
                k for k in set(public) | set(conn.config) if public.get(k) != conn.config.get(k)
            )
            conn.config = public
        changed_secrets = sorted(
            k for k in set(clean) | set(current) if clean.get(k) != current.get(k)
        )
        if changed_secrets:
            changes["write_only_fields"] = changed_secrets
            await _store_secrets(db, vault, conn, clean)
    if changes:
        try:
            async with db.begin_nested():
                await db.flush()
        except IntegrityError:
            raise Conflict("A connection with this name already exists in the project.") from None
    return changes


def _normalised(adapter: Adapter, config: dict[str, Any]) -> dict[str, Any]:
    try:
        return adapter.config_model.model_validate(
            {**config, **{k: "x" for k in adapter.config_model.secret_field_names()}}
        ).split()[0]
    except Exception:
        return config


def capabilities_out(
    profile: CapabilityProfile | None, proven: dict[str, list[str]] | None = None
) -> list[CapabilityOut]:
    """Capability levels; ``proven`` adds the engine versions on which the conformance
    suite verified each capability for this release."""
    if profile is None:
        return []
    out = []
    for key, definition in CAPABILITY_CATALOG.items():
        status = profile.capabilities[key]
        out.append(
            CapabilityOut(
                key=key,
                title=definition.title,
                description=definition.description,
                kind=definition.kind,
                planned_phase=definition.planned_phase,
                level=status.level.value,
                limitations=status.limitations,
                conditions=[c.model_dump() for c in status.conditions],
                verified_on=(proven or {}).get(key, []),
            )
        )
    return out


def test_out(result: ConnectionTestResult) -> ConnectionTestOut:
    return ConnectionTestOut(
        ok=result.ok,
        adapter_id=result.adapter_id,
        duration_ms=result.duration_ms,
        server=result.server.model_dump(mode="json") if result.server else None,
        health=result.health.model_dump(mode="json") if result.health else None,
        permissions=result.permissions.model_dump(mode="json") if result.permissions else None,
        capabilities=capabilities_out(result.capabilities) if result.capabilities else None,
        error=result.error,
        warnings=result.warnings,
    )


def summarise(result: ConnectionTestOut) -> dict[str, Any]:
    """What is persisted on the connection after a test (no secrets by construction)."""
    return {
        "ok": result.ok,
        "duration_ms": result.duration_ms,
        "server": result.server,
        "can_write": (result.permissions or {}).get("can_write"),
        "error": result.error,
        "warnings": result.warnings,
    }


def record_test(conn: DatabaseConnection, result: ConnectionTestOut) -> None:
    conn.last_tested_at = datetime.now(UTC)
    conn.last_test_ok = result.ok
    conn.last_test_result = summarise(result)
