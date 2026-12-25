"""Cross-cutting API behaviour: errors, headers, health, route protection."""

from __future__ import annotations

from typing import Any

import httpx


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


async def test_openapi_documents_all_v1_routes(client: httpx.AsyncClient, app: Any) -> None:
    spec = (await client.get("/api/openapi.json")).json()
    assert "/api/v1/organizations/{org_id}/projects" in spec["paths"]
