"""Production hardening: quotas, closed registration, metrics, key rotation, job recovery."""

from __future__ import annotations

import base64
import os
import uuid
from datetime import timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app import admin
from app.core.config import Settings
from app.core.db import Database, set_tenant_context
from app.jobs.dispatch import RecordingDispatcher
from app.jobs.service import create_job, utcnow
from app.observability.metrics import record_job
from app.vault.service import SealedSecret, vault_from_settings
from tests.conftest import PASSWORD, TEST_KEK


def _key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


class TestProductionGuards:
    def test_a_key_encryption_key_is_required(self) -> None:
        with pytest.raises(ValidationError, match="DBCL_SECRETS_KEK must be set"):
            Settings(environment="production", database_url="postgresql+asyncpg://a:s3cret@h/d")

    def test_the_shipped_database_password_is_refused(self) -> None:
        with pytest.raises(ValidationError, match="default database password"):
            Settings(environment="production", secrets_kek=_key())

    def test_a_proper_configuration_starts(self) -> None:
        Settings(
            environment="production",
            secrets_kek=_key(),
            database_url="postgresql+asyncpg://owner:s3cret@db/app",
        )


async def test_registration_can_be_closed(
    client: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "registration_enabled", False)
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": "new@example.com", "password": PASSWORD, "display_name": "New"},
    )
    assert response.status_code == 403


async def test_an_administrator_can_still_create_accounts(client: Any, settings: Settings) -> None:
    database = Database(settings)
    try:
        await admin.create_user(database, "Ops@Example.com", "Ops", PASSWORD)
    finally:
        await database.dispose()
    response = await client.post(
        "/api/v1/auth/login", json={"email": "ops@example.com", "password": PASSWORD}
    )
    assert response.status_code == 200


async def test_quotas_refuse_one_too_many(
    make_user: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "quota_organizations_per_user", 1)
    monkeypatch.setattr(settings, "quota_projects_per_org", 2)
    user = await make_user("quota@example.com")
    org = await user.create_org()
    again = await user.post("/api/v1/organizations", json={"name": "Second"})
    assert again.status_code == 409 and again.json()["code"] == "quota_exceeded"
    url = f"/api/v1/organizations/{org['id']}/projects"
    for name in ("one", "two"):
        assert (await user.post(url, json={"name": name})).status_code == 201
    third = await user.post(url, json={"name": "three"})
    assert third.status_code == 409 and third.json()["limit"] == 2


async def test_active_job_quota_spares_platform_follow_ups(
    make_user: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "quota_active_jobs_per_org", 1)
    user = await make_user("jobs@example.com")
    org_id = uuid.UUID((await user.create_org())["id"])
    database = Database(settings)

    async def queue(created_by: str | None) -> None:
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, org_id=org_id)
            await create_job(
                db, org_id=org_id, project_id=None, kind="graph.build", resource_type="project",
                resource_id=uuid.uuid4(), params={}, max_attempts=1,
                created_by=uuid.UUID(created_by) if created_by else None,
            )  # fmt: skip

    try:
        await queue(user.id)
        with pytest.raises(Exception, match="quota_active_jobs_per_org"):
            await queue(user.id)
        await queue(None)
    finally:
        await database.dispose()


async def test_stalled_jobs_are_sent_again(
    make_user: Any, settings: Settings, owner_engine: AsyncEngine
) -> None:
    user = await make_user("reap@example.com")
    org_id = uuid.UUID((await user.create_org())["id"])
    old, stale = utcnow() - timedelta(hours=2), utcnow() - timedelta(minutes=10)
    rows = {
        "lost": ("queued", 0, old, None),
        "fresh": ("queued", 0, utcnow(), None),
        "waiting_for_retry": ("queued", 1, stale, None),
        "abandoned": ("running", 1, old, stale),
        "alive": ("running", 1, old, utcnow()),
        "done": ("succeeded", 1, old, stale),
    }
    ids = {name: uuid.uuid4() for name in rows}
    async with owner_engine.begin() as conn:
        for name, (status, attempts, updated, beat) in rows.items():
            await conn.execute(
                text(
                    "insert into background_jobs (id, org_id, kind, status, resource_type, "
                    "resource_id, params, progress, attempts, max_attempts, cancel_requested, "
                    "created_at, updated_at, heartbeat_at) values (:id, :org, 'graph.build', "
                    ":status, 'project', :res, '{}', 0, :attempts, 3, false, :updated, "
                    ":updated, :beat)"
                ),
                {"id": ids[name], "org": org_id, "status": status, "res": uuid.uuid4(),
                 "attempts": attempts, "updated": updated, "beat": beat},
            )  # fmt: skip
    database, dispatcher = Database(settings), RecordingDispatcher()
    try:
        assert await admin.requeue_stalled(database, settings, dispatcher) == 2
    finally:
        await database.dispose()
    assert {job for job, _, _ in dispatcher.enqueued} == {ids["lost"], ids["abandoned"]}


async def test_key_rotation_rewraps_data_keys(make_user: Any, settings: Settings) -> None:
    user = await make_user("rotate@example.com")
    org_id = uuid.UUID((await user.create_org())["id"])
    record = uuid.uuid4()
    database = Database(settings)
    new_key = _key()
    rotated = settings.model_copy(
        update={
            "secrets_kek": Settings(secrets_kek=new_key).secrets_kek,
            "secrets_kek_id": "local-2",
            "secrets_previous_keks": Settings(
                secrets_previous_keks=f"local-1:{TEST_KEK}"
            ).secrets_previous_keks,
        }
    )
    try:
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, org_id=org_id)
            sealed: SealedSecret = await vault_from_settings(settings).encrypt(
                db, org_id, record, {"password": "p"}
            )
        assert await admin.rewrap_keys(database, rotated) == 1
        assert await admin.rewrap_keys(database, rotated) == 0
        # The old key is no longer needed.
        only_new = rotated.model_copy(update={"secrets_previous_keks": None})
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, org_id=org_id)
            assert await vault_from_settings(only_new).decrypt(db, org_id, record, sealed) == {
                "password": "p"
            }
    finally:
        await database.dispose()


async def test_metrics_need_the_token(
    client: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await client.get("/metrics")).status_code == 404
    monkeypatch.setattr(settings, "metrics_token", Settings(metrics_token="m-token").metrics_token)
    assert (await client.get("/metrics")).status_code == 401
    await client.get("/api/v1/organizations/00000000-0000-0000-0000-000000000000/projects")
    await record_job(settings, "graph.build", "succeeded")
    response = await client.get("/metrics", headers={"authorization": "Bearer m-token"})
    assert response.status_code == 200
    body = response.text
    # The full route template, never the raw path.
    assert 'route="/api/v1/organizations/{org_id}/projects"' in body
    assert "00000000-0000" not in body
    assert 'dbcl_jobs_executed_total{kind="graph.build",status="succeeded"}' in body
    assert "dbcl_queue_depth" in body
