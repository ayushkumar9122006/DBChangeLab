"""Cross-cutting API behaviour: errors, headers, health, route protection."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from app.api.router import PUBLIC_ENDPOINTS


async def test_problem_json_and_request_id(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/v1/does-not-exist", headers={"X-Request-ID": "abc-123"})
    assert resp.status_code == 404
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.headers["x-request-id"] == "abc-123"
    body = resp.json()
    assert body["status"] == 404 and body["request_id"] == "abc-123"


async def test_invalid_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz", headers={"X-Request-ID": "bad id\n<script>"})
    assert resp.headers["x-request-id"] != "bad id\n<script>"


async def test_security_headers(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in resp.headers["content-security-policy"]


async def test_health_and_readiness(client: httpx.AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    ready = await client.get("/readyz")
    body = ready.json()
    assert body["checks"]["database"] == "ok"
    # Redis is a real dependency; readiness must reflect it accurately either way.
    expected = 200 if body["checks"]["redis"] == "ok" else 503
    assert ready.status_code == expected


def _markers(dependant: Dependant) -> set[str]:
    found: set[str] = set()
    for dep in dependant.dependencies:
        call = dep.call
        if getattr(call, "__dbcl_permission__", None) is not None:
            found.add("permission")
        if getattr(call, "__dbcl_auth__", None) is not None:
            found.add("authenticated")
        found |= _markers(dep)
    return found


async def test_every_api_route_is_protected_or_explicitly_public(app: FastAPI) -> None:
    unprotected = []
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/v1"):
            continue
        for method in route.methods:
            if (method, route.path) in PUBLIC_ENDPOINTS:
                continue
            if not _markers(route.dependant):
                unprotected.append((method, route.path))
    assert unprotected == []


async def test_org_scoped_routes_require_a_permission(app: FastAPI) -> None:
    missing = [
        route.path
        for route in app.routes
        if isinstance(route, APIRoute)
        and "{org_id}" in route.path
        and "permission" not in _markers(route.dependant)
    ]
    assert missing == []


async def test_openapi_documents_all_v1_routes(client: httpx.AsyncClient, app: Any) -> None:
    spec = (await client.get("/api/openapi.json")).json()
    assert "/api/v1/organizations/{org_id}/projects" in spec["paths"]
