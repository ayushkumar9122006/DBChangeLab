"""Every API operation, checked for authentication, tenancy and role enforcement.

The routes come from the application itself, so a new route is covered without editing this.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.api.router import PUBLIC_ENDPOINTS
from app.auth.permissions import ROLE_PERMISSIONS, Permission, Role

# Global by design: identities, their sessions, and the migration version.
ORGS = "/api/v1/organizations"
NOT_TENANT_TABLES = {"alembic_version", "users", "user_sessions", "password_resets",
                     "user_identities", "email_verifications"}  # fmt: skip


def _permissions(dependant: Dependant) -> Iterator[Permission]:
    for dep in dependant.dependencies:
        permission = getattr(dep.call, "__dbcl_permission__", None)
        if permission is not None:
            yield permission
        yield from _permissions(dep)


def _operations(app: FastAPI) -> list[tuple[str, str, set[Permission]]]:
    # Not app.routes: FastAPI nests included routers there, and a loop over it that skips
    # what it does not recognise passes without having checked anything.
    found = [
        (method, route.path, set(_permissions(route.dependant)))
        for route in iter_route_contexts(app.routes)
        if route.path and route.path.startswith("/api/v1")
        for method in sorted(route.methods or ())
    ]
    assert len(found) > 100, "the route listing is broken"
    return found


def _url(path: str, org_id: str) -> str:
    """Real organization, otherwise ids that do not exist: nothing can be changed."""
    path = path.replace("{org_id}", org_id).replace("{format}", "json")
    return re.sub(r"\{\w+\}", lambda _: str(uuid.uuid4()), path)


async def _call(client: Any, method: str, url: str) -> httpx.Response:
    send = getattr(client, method.lower())
    body = {"json": {}} if method in ("POST", "PATCH") else {}
    response: httpx.Response = await send(url, **body)
    return response


async def test_every_operation_needs_a_session(app: FastAPI, client: httpx.AsyncClient) -> None:
    for method, path, _ in _operations(app):
        if (method, path) in PUBLIC_ENDPOINTS:
            continue
        response = await _call(client, method, _url(path, str(uuid.uuid4())))
        assert response.status_code == 401, (method, path, response.status_code)


async def test_an_outsider_cannot_tell_that_an_organization_exists(
    app: FastAPI, make_user: Any
) -> None:
    org = await (await make_user("owner@example.com")).create_org()
    outsider = await make_user("outsider@example.com")
    for method, path, _ in _operations(app):
        if "{org_id}" in path:
            response = await _call(outsider, method, _url(path, org["id"]))
            assert response.status_code == 404, (method, path, response.status_code)


async def test_every_operation_enforces_its_permission_for_every_role(
    app: FastAPI, make_user: Any
) -> None:
    owner = await make_user("owner@example.com")
    org = await owner.create_org()
    for role in (Role.VIEWER, Role.ANALYST, Role.MAINTAINER, Role.ADMIN):
        member = await make_user(f"{role.value}@example.com")
        added = await owner.post(
            f"{ORGS}/{org['id']}/members", json={"email": member.email, "role": role.value}
        )
        assert added.status_code == 201, added.text
        for method, path, needed in _operations(app):
            if "{org_id}" not in path:
                continue
            response = await _call(member, method, _url(path, org["id"]))
            allowed = needed <= ROLE_PERMISSIONS[role]
            assert (response.status_code != 403) is allowed, (role, method, path, response.text)
            assert response.status_code != 500, (role, method, path, response.text)


def test_every_organization_route_declares_a_permission(app: FastAPI) -> None:
    assert [p for _, p, needed in _operations(app) if "{org_id}" in p and not needed] == []


def test_viewers_cannot_change_anything(app: FastAPI) -> None:
    # A read with a request body, answered from stored evidence.
    reads = {"/api/v1/organizations/{org_id}/projects/{project_id}/assistant/explain"}
    writable = [
        (method, path)
        for method, path, needed in _operations(app)
        if "{org_id}" in path
        and method != "GET"
        and path not in reads
        and needed <= ROLE_PERMISSIONS[Role.VIEWER]
    ]
    assert writable == []


async def test_every_tenant_table_has_forced_row_level_security(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        rows = await conn.execute(
            text(
                "select relname, relrowsecurity and relforcerowsecurity and exists "
                "(select 1 from pg_policy where polrelid = c.oid) from pg_class c "
                "where relkind in ('r', 'p') and relnamespace = 'public'::regnamespace"
            )
        )
    unprotected = {name for name, ok in rows if not ok}
    assert unprotected == NOT_TENANT_TABLES
