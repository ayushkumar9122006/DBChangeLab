"""Repositories, GitHub access and source scan jobs.

GitHub is replaced by an in-process fake that speaks the same REST protocol (the App
JWT is verified with the test key, tokens are checked on every request). The code that
is analysed is the real demo application from ``demo/``, packed as GitHub packs
repository archives. ``test_live_public_github_scan`` fetches this repository from the
real GitHub API and only runs when ``DBCL_LIVE_GITHUB=1``.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import tarfile
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.jobs.runner import execute_job
from app.source import executor, providers, webhooks
from app.source.archive import ArchiveError, extract
from app.source.github import GithubClient, check_state, make_state, split_full_name, validate_ref
from app.source.providers import code_url, parse_repository
from tests.conftest import ORGS, ApiUser
from tests.test_connections import _member

DEMO = Path(__file__).resolve().parents[2] / "demo"
SHA = "0123456789abcdef0123456789abcdef01234567"
SECRET = "do-not-store-this-value-9b1c"  # gitleaks:allow
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()


def _tarball(root: Path, prefix: str, extra: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(prefix)
        info.type = tarfile.DIRTYPE
        tar.addfile(info)
        for path in sorted(root.rglob("*")):
            if path.is_file():
                tar.add(path, arcname=f"{prefix}/{path.relative_to(root).as_posix()}")
        for name, data in (extra or {}).items():
            member = tarfile.TarInfo(f"{prefix}/{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return buf.getvalue()


class FakeGithub:
    """Enough of api.github.com, github.com and codeload for the scan flow."""

    def __init__(self) -> None:
        self.repos = {
            "acme/shop": {"id": 101, "full_name": "acme/shop", "private": False, "default_branch": "main"},
            "acme/secret-shop": {"id": 102, "full_name": "acme/secret-shop", "private": True, "default_branch": "trunk"},
        }  # fmt: skip
        self.archive = _tarball(
            DEMO, f"acme-shop-{SHA[:7]}", {".env": f"TOKEN={SECRET}\n".encode()}
        )
        self.tokens: dict[str, dict[str, Any]] = {}
        self.fail_commits = 0
        self.rate_limit_reset: float | None = None
        self.requests: list[httpx.Request] = []

    def _auth(self, request: httpx.Request) -> str | None:
        value = request.headers.get("authorization", "")
        return value.removeprefix("Bearer ") or None

    def handle(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911, PLR0912
        self.requests.append(request)
        url, path, token = request.url, request.url.path, self._auth(request)
        if url.host == "codeload.test":
            assert token is None, "the token must not be forwarded to the archive host"
            return httpx.Response(200, content=self.archive)
        if url.host == "github.test" and path == "/login/oauth/access_token":
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            if form.get("code") != "good-code" or form.get("client_secret") != "client-secret":
                return httpx.Response(200, json={"error": "bad_verification_code"})
            return httpx.Response(200, json={"access_token": "user-token"})
        if path.startswith("/app/"):
            claims = jwt.decode(token or "", KEY.public_key(), algorithms=["RS256"])
            assert claims["iss"] == "4242" and claims["exp"] - time.time() <= 600
            if path == "/app/installations/77" and request.method == "GET":
                return httpx.Response(200, json={
                    "id": 77, "account": {"login": "acme", "type": "Organization"},
                    "repository_selection": "selected",
                    "permissions": {"contents": "read", "metadata": "read"},
                })  # fmt: skip
            if path == "/app/installations/77/access_tokens":
                body = json.loads(request.content or b"{}")
                assert body["permissions"] == {"contents": "read", "metadata": "read"}
                minted = f"inst-token-{len(self.tokens)}"
                self.tokens[minted] = body
                return httpx.Response(201, json={"token": minted})
            return httpx.Response(404)
        if path == "/user/installations":
            assert token == "user-token"
            return httpx.Response(200, json={"installations": [{"id": 77}]})
        if path == "/installation/repositories":
            assert token in self.tokens
            return httpx.Response(200, json={"repositories": [self.repos["acme/secret-shop"]]})
        parts = path.strip("/").split("/")
        if parts[0] != "repos" or len(parts) < 3:
            return httpx.Response(404)
        full = f"{parts[1]}/{parts[2]}"
        repo = self.repos.get(full)
        if repo is None:
            return httpx.Response(404)
        if repo["private"] and token != "server-token":
            grant = self.tokens.get(token or "")
            if grant is None or grant.get("repositories") != [parts[2]]:
                return httpx.Response(404)  # GitHub hides private repositories
        if len(parts) == 3:
            return httpx.Response(200, json=repo)
        if parts[3] == "commits":
            if self.fail_commits:
                self.fail_commits -= 1
                return httpx.Response(503)
            if self.rate_limit_reset is not None:
                reset, self.rate_limit_reset = self.rate_limit_reset, None
                return httpx.Response(403, headers={
                    "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(reset)),
                }, json={"message": "API rate limit exceeded"})  # fmt: skip
            ref = "/".join(parts[4:])
            if ref not in ("main", "trunk", "v1.0"):
                return httpx.Response(404)
            return httpx.Response(200, json={"sha": SHA})
        if parts[3] == "tarball" and parts[4] == SHA:
            return httpx.Response(
                302, headers={"location": f"https://codeload.test/{full}/legacy.tar.gz/{SHA}"}
            )
        return httpx.Response(404)


GITHUB_SETTINGS = {
    "github_api_url": "https://api.github.test",
    "github_web_url": "https://github.test",
    "github_app_id": "4242",
    "github_app_slug": "dbchangelab-test",
    "github_app_private_key": SecretStr(PEM),
    "github_app_client_id": "client-id",
    "github_app_client_secret": SecretStr("client-secret"),
}


@pytest.fixture
def fake() -> Iterator[FakeGithub]:
    github = FakeGithub()
    original = executor.github_client_factory
    executor.github_client_factory = lambda s: GithubClient(
        s.model_copy(update=GITHUB_SETTINGS), transport=httpx.MockTransport(github.handle)
    )
    yield github
    executor.github_client_factory = original


@pytest.fixture
async def src(setup: dict[str, Any], app: Any, fake: FakeGithub) -> AsyncIterator[dict[str, Any]]:
    app.state.job_dispatcher.enqueued.clear()
    original = app.state.settings
    app.state.settings = original.model_copy(update=GITHUB_SETTINGS)
    org_id, project_id = setup["org"]["id"], setup["project"]["id"]
    project = f"{ORGS}/{org_id}/projects/{project_id}"
    yield {**setup, "app": app, "fake": fake, "project_url": project, "repos": f"{project}/repositories",
           "org_url": f"{ORGS}/{org_id}", "jobs": f"{ORGS}/{org_id}/jobs"}  # fmt: skip
    app.state.settings = original


async def _run(app: Any, job: dict[str, Any]) -> Any:
    return await execute_job(
        app.state.database, app.state.vault, app.state.connector_runtime,
        uuid.UUID(job["id"]), uuid.UUID(job["org_id"]),
    )  # fmt: skip


async def _add(s: dict[str, Any], user: ApiUser | None = None, **body: Any) -> httpx.Response:
    return await (user or s["owner"]).post(s["repos"], json={"repository": "acme/shop", **body})


async def _scan(s: dict[str, Any], repo: dict[str, Any], **body: Any) -> dict[str, Any]:
    resp = await s["owner"].post(f"{s['repos']}/{repo['id']}/scans", json=body or None)
    assert resp.status_code == 202, resp.text
    outcome = await _run(s["app"], resp.json())
    assert outcome.retry_in is None
    job: dict[str, Any] = (await s["owner"].get(f"{s['jobs']}/{resp.json()['id']}")).json()
    return job


# -- unit: names, refs, state, archives ------------------------------------------------------
@pytest.mark.unit
def test_repository_names_and_refs() -> None:
    assert split_full_name("acme/shop") == ("acme", "shop")
    assert split_full_name("https://github.com/acme/shop.git") == ("acme", "shop")
    for bad in ("acme", "acme/shop/x", "../x", "acme/..", "-bad/x", "a b/c"):
        with pytest.raises(ValueError):
            split_full_name(bad)
    assert validate_ref("release/1.2") == "release/1.2"
    for bad in ("../x", "-x", "a..b", "x/", "a b", "x;rm"):
        with pytest.raises(ValueError):
            validate_ref(bad)


@pytest.mark.unit
def test_install_state_is_bound_to_org_user_and_time() -> None:
    settings = Settings(**GITHUB_SETTINGS)  # type: ignore[arg-type]
    org, user = uuid.uuid4(), uuid.uuid4()
    state = make_state(settings, org, user)
    assert check_state(settings, state, org, user)
    assert not check_state(settings, state, uuid.uuid4(), user)
    assert not check_state(settings, state, org, uuid.uuid4())
    assert not check_state(settings, state, org, user, now=time.time() + 3600)
    assert not check_state(settings, state[:-2] + "AA", org, user)
    assert not check_state(settings, "garbage", org, user)
    other = settings.model_copy(update={"github_app_client_secret": SecretStr("different")})
    assert not check_state(other, state, org, user)


def _tar(members: list[tarfile.TarInfo], data: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for m in members:
            payload = (data or {}).get(m.name)
            if payload is not None:
                m.size = len(payload)
            tar.addfile(m, io.BytesIO(payload) if payload is not None else None)
    return buf.getvalue()


def _tarinfo(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    return info


@pytest.mark.unit
def test_archive_extraction_is_contained(tmp_path: Path) -> None:
    archive = tmp_path / "a.tar.gz"
    archive.write_bytes(_tar(
        [_tarinfo("top", tarfile.DIRTYPE), _tarinfo("top/ok.py"), _tarinfo("top/../../escape.py"),
         _tarinfo("/abs.py"), _tarinfo("top/link.py", tarfile.SYMTYPE, "/etc/passwd"),
         _tarinfo("top/hard.py", tarfile.LNKTYPE, "top/ok.py"), _tarinfo("top/dev", tarfile.CHRTYPE)],
        {"top/ok.py": b"x = 1\n", "top/../../escape.py": b"bad", "/abs.py": b"bad"},
    ))  # fmt: skip
    dest = tmp_path / "out"
    dest.mkdir()
    stats = extract(archive, dest, max_files=100, max_bytes=10_000)
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")) == ["ok.py"]
    assert stats.skipped_links == 2 and stats.skipped_unsafe >= 2
    assert not (tmp_path / "escape.py").exists()
    assert oct((dest / "ok.py").stat().st_mode & 0o777) == "0o600"


@pytest.mark.unit
def test_archive_limits(tmp_path: Path) -> None:
    archive = tmp_path / "a.tar.gz"
    files = {f"top/f{i}.py": b"x" * 100 for i in range(5)}
    archive.write_bytes(_tar([_tarinfo(n) for n in files], files))
    with pytest.raises(ArchiveError, match="more than 3 files"):
        extract(archive, tmp_path, max_files=3, max_bytes=10_000)
    with pytest.raises(ArchiveError, match="exceeds 250 bytes"):
        extract(archive, tmp_path, max_files=100, max_bytes=250)
    (tmp_path / "bad.tar.gz").write_bytes(b"not a tarball")
    with pytest.raises(ArchiveError) as exc:
        extract(tmp_path / "bad.tar.gz", tmp_path, max_files=1, max_bytes=1)
    assert exc.value.category == "invalid_archive"


# -- repositories ---------------------------------------------------------------------------
async def test_register_public_repository_and_permissions(
    src: dict[str, Any], make_user: Any
) -> None:
    resp = await _add(src)
    assert resp.status_code == 201, resp.text
    repo = resp.json()
    assert (repo["full_name"], repo["default_branch"], repo["private"], repo["access"]) == (
        "acme/shop", "main", False, "public",
    )  # fmt: skip
    assert repo["store_query_text"] is False
    assert repo["html_url"] == "https://github.test/acme/shop"
    assert (await _add(src)).status_code == 409

    # A private repository cannot be added for anonymous access.
    resp = await _add(src, repository="acme/secret-shop")
    assert resp.status_code == 422
    assert "not a public GitHub repository" in resp.json()["detail"]
    assert (await _add(src, repository="nope/missing")).status_code == 422
    assert (await _add(src, repository="not a repo")).status_code == 422

    viewer = await _member(make_user, src, "viewer@example.com", "viewer")
    analyst = await _member(make_user, src, "analyst@example.com", "analyst")
    assert (await _add(src, user=viewer, repository="acme/x")).status_code == 403
    assert (await _add(src, user=analyst, repository="acme/x")).status_code == 403
    assert (await viewer.get(src["repos"])).status_code == 200
    assert (await viewer.post(f"{src['repos']}/{repo['id']}/scans")).status_code == 403
    resp = await analyst.post(f"{src['repos']}/{repo['id']}/scans")
    assert resp.status_code == 202

    resp = await src["owner"].patch(f"{src['repos']}/{repo['id']}", json={"store_query_text": True})
    assert resp.json()["store_query_text"] is True
    bad = await src["owner"].patch(f"{src['repos']}/{repo['id']}", json={"default_branch": "../x"})
    assert bad.status_code == 422


async def test_tenant_isolation(
    src: dict[str, Any], make_user: Any, owner_engine: AsyncEngine
) -> None:
    repo = (await _add(src)).json()
    job = await _scan(src, repo)
    scan_id = job["result"]["scan_id"]
    other: ApiUser = await make_user("other@example.com")
    other_org = await other.create_org("Other")
    other_project = (
        await other.post(f"{ORGS}/{other_org['id']}/projects", json={"name": "P"})
    ).json()
    # Another organization cannot reach the repository, by its own URLs or by ours.
    assert (await other.get(src["repos"])).status_code == 404
    url = f"{ORGS}/{other_org['id']}/projects/{other_project['id']}"
    assert (await other.get(f"{url}/repositories/{repo['id']}")).status_code == 404
    assert (await other.get(f"{url}/scans/{scan_id}")).status_code == 404
    assert (await other.get(f"{url}/scans/{scan_id}/facts")).status_code == 404
    # Row-level security: the application role sees nothing without the tenant context.
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        for table in (
            "source_repositories",
            "source_scans",
            "source_facts",
            "source_components",
            "source_files",
        ):
            assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
        await conn.execute(text("RESET ROLE"))
        # Facts cannot point at another organization's scan.
        with pytest.raises(Exception, match="does not belong"):
            await conn.execute(text(
                "INSERT INTO source_files (scan_id, path, org_id, language, size, status, error_nodes) "
                "VALUES (:s, 'x.py', :o, 'python', 1, 'analyzed', 0)"
            ), {"s": scan_id, "o": other_org["id"]})  # fmt: skip


# -- scans ----------------------------------------------------------------------------------
async def test_scan_demo_repository_end_to_end(
    src: dict[str, Any], owner_engine: AsyncEngine
) -> None:
    repo = (await _add(src)).json()
    job = await _scan(src, repo)
    assert job["status"] == "succeeded", job
    assert job["result"]["commit_sha"] == SHA
    scan_url = f"{src['project_url']}/scans/{job['result']['scan_id']}"
    scan = (await src["owner"].get(scan_url)).json()
    assert scan["ref"] == "main" and scan["commit_sha"] == SHA and scan["complete"] is True
    assert scan["query_text_stored"] is False
    assert scan["stats"]["facts"] > 40
    assert {"python", "typescript", "sql", "prisma"} <= set(scan["languages"])
    assert {m["tool"] for m in scan["migrations"]} == {"alembic", "prisma"}
    assert any(d["name"] == "ioredis" and d["source"] == "manifest" for d in scan["dependencies"])

    # Every database family the demo uses shows up, with evidence and locations.
    target_list = (await src["owner"].get(f"{scan_url}/targets")).json()
    # Facts with a known engine and facts without one are summarised separately: an
    # unknown engine is never labelled with another fact's engine.
    keyed = {(t["kind"], t["name"], t["engine"]) for t in target_list}
    assert len(keyed) == len(target_list)
    assert {("table", "products", "postgresql"), ("table", "products", None)} <= keyed
    targets = {(t["kind"], t["name"], t["engine"]): t for t in target_list}
    assert ("table", "orders", None) in targets
    assert ("collection", "product_reviews", "mongodb") in targets
    assert ("key_pattern", "cart:*", "redis") in targets
    assert targets[("table", "orders", None)]["operations"]["read"] >= 2

    facts = (
        await src["owner"].get(
            f"{scan_url}/facts",
            params={"target": "orders", "operation": "write", "certainty": "exact"},
        )
    ).json()["items"]
    fact = facts[0]
    assert fact["location"]["path"] == "orders-api/app/main.py"
    assert fact["location"]["url"].startswith(
        f"https://github.test/acme/shop/blob/{SHA}/orders-api/app/main.py#L"
    )
    assert fact["query"] is None and fact["query_sha256"]  # query text not stored by default
    assert fact["component_id"]

    endpoints = (
        await src["owner"].get(f"{scan_url}/components", params={"kind": "endpoint"})
    ).json()["items"]
    cancel = next(e for e in endpoints if e["name"] == "POST /orders/{order_id}/cancel")
    assert cancel["fact_count"] >= 2 and cancel["framework"] == "fastapi"
    linked = (
        await src["owner"].get(f"{scan_url}/facts", params={"component_id": cancel["id"]})
    ).json()["items"]
    assert {f["target"]["name"] for f in linked} >= {"orders", "order:*"}
    jobs = (await src["owner"].get(f"{scan_url}/components", params={"kind": "job"})).json()[
        "items"
    ]
    assert {"orders.send_receipt", "checkout", "cron 15 3 * * *"} <= {j["name"] for j in jobs}
    search = (await src["owner"].get(f"{scan_url}/components", params={"q": "cart"})).json()[
        "items"
    ]
    assert search and all("cart" in c["name"].lower() for c in search)

    # Paging is stable and complete.
    seen, cursor = [], None
    while True:
        params: dict[str, Any] = {"limit": 7}
        if cursor:
            params["cursor"] = cursor
        page = (await src["owner"].get(f"{scan_url}/facts", params=params)).json()
        seen += [f["id"] for f in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == scan["stats"]["facts"]

    # The secret file was never opened and nothing of it was stored.
    files = (
        await src["owner"].get(f"{scan_url}/files", params={"status": "skipped_sensitive"})
    ).json()
    assert [f["path"] for f in files] == [".env"] and files[0]["sha256"] is None
    async with owner_engine.connect() as conn:
        for table in (
            "source_files",
            "source_facts",
            "source_components",
            "source_scans",
            "background_jobs",
            "audit_events",
        ):
            dump = await conn.scalar(
                text(f"SELECT coalesce(string_agg(t::text, ''), '') FROM {table} t")
            )
            assert SECRET not in dump, table
    # No checkout is left behind.
    leftovers = [p for p in Path(os.environ.get("TMPDIR", "/tmp")).glob("dbcl-scan-*")]  # noqa: S108
    assert leftovers == []

    history = (await src["owner"].get(f"{src['repos']}/{repo['id']}/scans")).json()["items"]
    assert [h["id"] for h in history] == [scan["id"]]
    audit = (await src["owner"].get(f"{src['org_url']}/audit-events")).json()["items"]
    assert {"repository.create", "source.scan.request", "source.scan.complete"} <= {
        a["action"] for a in audit
    }


async def test_query_text_is_stored_only_when_enabled(src: dict[str, Any]) -> None:
    repo = (await _add(src, store_query_text=True)).json()
    job = await _scan(src, repo, ref="v1.0")
    scan_url = f"{src['project_url']}/scans/{job['result']['scan_id']}"
    facts = (
        await src["owner"].get(
            f"{scan_url}/facts",
            params={"target": "customers", "certainty": "exact", "operation": "read"},
        )
    ).json()["items"]
    assert any(f["query"] and "lifetime_value" in f["query"] for f in facts)
    assert (await src["owner"].get(scan_url)).json()["ref"] == "v1.0"


async def test_scan_failures_retries_and_cancellation(src: dict[str, Any]) -> None:
    repo = (await _add(src)).json()
    scans = f"{src['repos']}/{repo['id']}/scans"
    # Unknown ref: fails without retry.
    job = await _scan(src, repo, ref="no-such-branch")
    assert job["status"] == "failed" and job["error"]["category"] == "not_found"
    assert (await src["owner"].post(scans, json={"ref": "../../etc"})).status_code == 422

    # GitHub outage: retried with backoff, then succeeds.
    src["fake"].fail_commits = 1
    resp = await src["owner"].post(scans)
    outcome = await _run(src["app"], resp.json())
    assert outcome.retry_in == 30.0
    queued = (await src["owner"].get(f"{src['jobs']}/{resp.json()['id']}")).json()
    assert queued["status"] == "queued" and queued["error"]["category"] == "network_error"
    assert (await src["owner"].post(scans)).json()["id"] == queued["id"]  # one active scan
    await _run(src["app"], resp.json())
    done = (await src["owner"].get(f"{src['jobs']}/{resp.json()['id']}")).json()
    assert done["status"] == "succeeded"

    # Rate limited: the retry waits until GitHub's reset time, not the short backoff.
    src["fake"].rate_limit_reset = time.time() + 600
    resp = await src["owner"].post(scans)
    outcome = await _run(src["app"], resp.json())
    assert outcome.retry_in is not None and 590 <= outcome.retry_in <= 601
    queued = (await src["owner"].get(f"{src['jobs']}/{resp.json()['id']}")).json()
    assert queued["error"]["category"] == "rate_limited"
    assert "Try again in about 10 minute(s)" in queued["error"]["message"]
    await _run(src["app"], resp.json())
    assert (await src["owner"].get(f"{src['jobs']}/{resp.json()['id']}")).json()[
        "status"
    ] == "succeeded"

    # Cancelled before a worker picks it up.
    resp = await src["owner"].post(scans)
    assert (await src["owner"].post(f"{src['jobs']}/{resp.json()['id']}/cancel")).status_code == 200
    await _run(src["app"], resp.json())
    assert (await src["owner"].get(f"{src['jobs']}/{resp.json()['id']}")).json()[
        "status"
    ] == "cancelled"

    # Archive over the size limit.
    original = executor.github_client_factory
    executor.github_client_factory = lambda s: original(
        s.model_copy(update={"source_archive_max_bytes": 1_000_000})
    )
    src["fake"].archive = os.urandom(1_200_000)
    try:
        job = await _scan(src, repo)
    finally:
        executor.github_client_factory = original
    assert job["status"] == "failed" and job["error"]["category"] == "archive_too_large"

    # Deleting the repository removes its scans.
    assert (await src["owner"].delete(f"{src['repos']}/{repo['id']}")).status_code == 204
    assert (
        await src["owner"].get(f"{src['project_url']}/scans/{done['result']['scan_id']}")
    ).status_code == 404


async def test_github_app_installation_and_private_repository(
    src: dict[str, Any], make_user: Any
) -> None:
    org_url = src["org_url"]
    status = (await src["owner"].get(f"{org_url}/github")).json()
    assert status == {
        "public_repositories": True,
        "app_configured": True,
        "app_slug": "dbchangelab-test",
    }
    start = (await src["owner"].post(f"{org_url}/github/install")).json()
    assert start["url"].startswith(
        "https://github.test/apps/dbchangelab-test/installations/new?state="
    )
    state = start["url"].split("state=", 1)[1].replace("%3D", "=")
    link = f"{org_url}/github/installations"

    # Wrong OAuth code: not linked. Forged/foreign state: not linked.
    resp = await src["owner"].post(
        link, json={"installation_id": 77, "code": "bad", "state": state}
    )
    assert resp.status_code in (403, 422)
    admin2 = await _member(make_user, src, "admin2@example.com", "admin")
    resp = await admin2.post(
        link, json={"installation_id": 77, "code": "good-code", "state": state}
    )
    assert resp.status_code == 422  # the state was issued to another user
    # Valid state and code, but an installation this GitHub user cannot see: refused.
    resp = await src["owner"].post(
        link, json={"installation_id": 99, "code": "good-code", "state": state}
    )
    assert resp.status_code == 403, resp.text
    maintainer = await _member(make_user, src, "maint@example.com", "maintainer")
    assert (await maintainer.post(f"{org_url}/github/install")).status_code == 403

    resp = await src["owner"].post(
        link, json={"installation_id": 77, "code": "good-code", "state": state}
    )
    assert resp.status_code == 201, resp.text
    inst = resp.json()
    assert (inst["account_login"], inst["permissions"]) == (
        "acme",
        {"contents": "read", "metadata": "read"},
    )
    repos = (await src["owner"].get(f"{link}/{inst['id']}/repositories")).json()
    assert [r["full_name"] for r in repos] == ["acme/secret-shop"]

    repo = (
        await _add(
            src, repository="acme/secret-shop", access="github_app", installation_id=inst["id"]
        )
    ).json()
    assert repo["private"] is True and repo["default_branch"] == "trunk"
    job = await _scan(src, repo)
    assert job["status"] == "succeeded", job
    # Every token was narrowed to the one repository and contents:read.
    scoped = [g for g in src["fake"].tokens.values() if "repositories" in g]
    assert scoped and all(g["repositories"] == ["secret-shop"] for g in scoped)

    # Unlinking the installation stops further scans of the private repository.
    assert (await src["owner"].delete(f"{link}/{inst['id']}")).status_code == 204
    job = await _scan(src, repo)
    assert job["status"] == "failed" and job["error"]["category"] == "configuration_error"


async def test_github_app_not_configured(setup: dict[str, Any], app: Any) -> None:
    org_url = f"{ORGS}/{setup['org']['id']}"
    status = (await setup["owner"].get(f"{org_url}/github")).json()
    assert status["app_configured"] is False and status["public_repositories"] is True
    assert (await setup["owner"].post(f"{org_url}/github/install")).status_code == 503


async def test_server_token_never_reads_a_private_repository(
    src: dict[str, Any], fake: FakeGithub
) -> None:
    tokened = GITHUB_SETTINGS | {"github_public_token": SecretStr("server-token")}
    settings = src["app"].state.settings.model_copy(update=tokened)
    src["app"].state.settings = settings
    executor.github_client_factory = lambda s: GithubClient(
        s.model_copy(update=tokened), transport=httpx.MockTransport(fake.handle)
    )
    resp = await _add(src, repository="acme/secret-shop")
    assert resp.status_code == 422
    assert "not a public GitHub repository" in resp.json()["detail"]

    repo = (await _add(src)).json()
    assert (await _scan(src, repo))["status"] == "succeeded"
    assert {fake._auth(r) for r in fake.requests if r.url.host != "codeload.test"} == {
        "server-token"
    }
    # Made private after it was added: nothing more is fetched.
    fake.repos["acme/shop"]["private"] = True
    fake.requests.clear()
    job = await _scan(src, repo)
    assert job["status"] == "failed" and job["error"]["category"] == "not_found"
    assert not any("tarball" in r.url.path for r in fake.requests)


# -- other hosts and push webhooks ----------------------------------------------------------
def test_repository_hosts_and_links() -> None:
    assert parse_repository("acme/shop") == ("github", "acme", "shop")
    assert parse_repository("https://gitlab.com/a/b/c.git") == ("gitlab", "a/b", "c")
    assert parse_repository("bitbucket.org/team/app") == ("bitbucket", "team", "app")
    for bad in ("gitlab.com/a", "bitbucket.org/a/b/c", "gitlab.com/a/../b", "example.com/a/b",
                "https://gitlab.com.evil.test/a/b"):  # fmt: skip
        with pytest.raises(ValueError):
            parse_repository(bad)
    web = "https://github.com"
    assert code_url(web, "a/b", "s", "x.py", 3, 5) == f"{web}/a/b/blob/s/x.py#L3-L5"
    assert code_url(web, "gitlab.com/a/b", "s", "x.py", 3, 5) == (
        "https://gitlab.com/a/b/-/blob/s/x.py#L3-5"
    )
    assert code_url(web, "bitbucket.org/a/b", "s", "x.py", 3) == (
        "https://bitbucket.org/a/b/src/s/x.py#lines-3"
    )


@pytest.mark.parametrize("provider", ["github", "gitlab", "bitbucket"])
def test_webhook_senders_are_checked(provider: str) -> None:
    after = {"ref": "refs/heads/feature/x", "after": SHA}
    body = json.dumps(
        {"push": {"changes": [{"new": {"type": "branch", "name": "feature/x"}}, {"new": None}]}}
        if provider == "bitbucket" else after
    ).encode()  # fmt: skip
    signed = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    headers = {
        "github": {"x-github-event": "push", "x-hub-signature-256": signed},
        "gitlab": {"x-gitlab-event": "Push Hook", "x-gitlab-token": "s3cret"},
        "bitbucket": {"x-event-key": "repo:push", "x-hub-signature": signed},
    }[provider]
    assert webhooks.authentic(provider, "s3cret", headers, body)
    assert not webhooks.authentic(provider, "other", headers, body)
    assert not webhooks.authentic(provider, "s3cret", {}, body)
    assert webhooks.pushed_branches(provider, headers, body) == {"feature/x"}
    assert webhooks.pushed_branches(provider, {}, body) == set()
    for junk in (b"", b"[]", b"null", b'{"push": 1}'):
        assert webhooks.pushed_branches(provider, headers, junk) == set()
    deleted = json.dumps(after | {"after": "0" * 40}).encode()
    assert webhooks.pushed_branches(provider, headers, deleted) == set()


async def test_push_webhook_starts_a_scan(
    src: dict[str, Any], client: httpx.AsyncClient, make_user: Any
) -> None:
    repo = (await _add(src)).json()
    assert repo["push_webhook"] is False
    hook = f"{src['repos']}/{repo['id']}/webhook"
    made = (await src["owner"].post(hook)).json()
    path = made["url"]
    assert path == f"/api/v1/webhooks/push/{src['org']['id']}/{repo['id']}"
    shown = await src["owner"].get(f"{src['repos']}/{repo['id']}")
    assert shown.json()["push_webhook"] is True and made["secret"] not in shown.text

    async def push(ref: str, secret: str, event: str = "push") -> httpx.Response:
        body = json.dumps({"ref": ref, "after": SHA}).encode()
        sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return await client.post(path, content=body, headers={
            "content-type": "application/json", "x-github-event": event,
            "x-hub-signature-256": sig,
        })  # fmt: skip

    queue = src["app"].state.job_dispatcher.enqueued
    assert (await push("refs/heads/main", "wrong")).status_code == 404
    assert (await push("refs/heads/other", made["secret"])).json() == {"scan": "not_needed"}
    assert (await push("", made["secret"], "ping")).json() == {"scan": "not_needed"}
    assert queue == []
    assert (await push("refs/heads/main", made["secret"])).json() == {"scan": "started"}
    assert (await push("refs/heads/main", made["secret"])).json() == {"scan": "already_running"}
    assert len(queue) == 1
    await execute_job(
        src["app"].state.database, src["app"].state.vault, src["app"].state.connector_runtime,
        *queue[0][:2],
    )  # fmt: skip
    scans = (await src["owner"].get(f"{src['repos']}/{repo['id']}/scans")).json()["items"]
    assert [s["commit_sha"] for s in scans] == [SHA]
    assert (await src["owner"].get(f"{src['repos']}/{repo['id']}")).json()["webhook_received_at"]

    again = (await src["owner"].post(hook)).json()  # a new secret ends the old one
    assert (await push("refs/heads/main", made["secret"])).status_code == 404
    viewer = await _member(make_user, src, "hooks@example.com", "viewer")
    assert (await viewer.post(hook)).status_code == 403
    assert (await src["owner"].delete(hook)).status_code == 204
    assert (await push("refs/heads/main", again["secret"])).status_code == 404


@pytest.mark.parametrize(
    ("url", "token", "authorization"),
    [
        ("https://gitlab.com/acme/tools/shop", "glpat-secret-value", "Bearer glpat-secret-value"),
        ("https://bitbucket.org/acme/shop", "me@example.com:api-secret", "Basic "),
    ],
)
async def test_private_repository_with_a_token(
    src: dict[str, Any], url: str, token: str, authorization: str
) -> None:
    """Against a stand-in for the host: what is sent, and that the token stays hidden."""
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get("authorization", ""))
        if not sent[-1].startswith(authorization):
            return httpx.Response(404)
        path = request.url.path
        if "archive" in path or "/get/" in path:
            return httpx.Response(404)  # the scan need not finish for this test
        if "commit" in path:
            return httpx.Response(200, json={"id": SHA, "hash": SHA})
        name = url.split(".", 1)[1].split("/", 1)[1]
        return httpx.Response(200, json={
            "id": 7, "path_with_namespace": name, "full_name": name, "visibility": "private",
            "is_private": True, "default_branch": "main", "mainbranch": {"name": "main"},
        })  # fmt: skip

    provider = "gitlab" if "gitlab" in url else "bitbucket"
    original = providers.CLIENTS[provider]
    providers.CLIENTS[provider] = lambda s: original(s, httpx.MockTransport(handle))  # type: ignore[call-arg]
    try:
        add = {"repository": url, "access": "token", "token": token}
        bad = await src["owner"].post(src["repos"], json={**add, "token": "has a space in it"})
        assert bad.status_code == 422 and "space in it" not in bad.text
        public = await src["owner"].post(src["repos"], json={"repository": url})
        assert public.status_code == 422  # anonymous requests see nothing
        resp = await src["owner"].post(src["repos"], json=add)
        assert resp.status_code == 201, resp.text
        repo = resp.json()
        assert repo["private"] is True and repo["access"] == "token" and token not in resp.text
        sent.clear()
        job = await _scan(src, repo)
        assert sent and all(h.startswith(authorization) for h in sent)
        assert token not in json.dumps(job)
        one = f"{src['repos']}/{repo['id']}"
        assert token not in (await src["owner"].get(one)).text
        replaced = await src["owner"].put(f"{one}/token", json={"token": token})
        assert replaced.status_code == 204, replaced.text
    finally:
        providers.CLIENTS[provider] = original


@pytest.mark.skipif(os.environ.get("DBCL_LIVE_HOSTS") != "1", reason="set DBCL_LIVE_HOSTS=1")
@pytest.mark.parametrize(
    ("url", "code_link"),
    [
        ("https://gitlab.com/docker-web/postgresql-flask-rest-api-docker-example", "/-/blob/"),
        ("https://bitbucket.org/atlassian/django_scim", "/src/"),
    ],
)
async def test_live_scan_of_other_hosts(
    setup: dict[str, Any], app: Any, url: str, code_link: str
) -> None:
    """Fetches a small public repository from the real host and analyses it."""
    org_id, project_id = setup["org"]["id"], setup["project"]["id"]
    project = f"{ORGS}/{org_id}/projects/{project_id}"
    resp = await setup["owner"].post(f"{project}/repositories", json={"repository": url})
    assert resp.status_code == 201, resp.text
    repo = resp.json()
    assert repo["html_url"] == url and repo["access"] == "public"
    job = (await setup["owner"].post(f"{project}/repositories/{repo['id']}/scans")).json()
    await _run(app, job)
    done = (await setup["owner"].get(f"{ORGS}/{org_id}/jobs/{job['id']}")).json()
    assert done["status"] == "succeeded", done.get("error")
    scan = f"{project}/scans/{done['result']['scan_id']}"
    files = (await setup["owner"].get(scan)).json()["languages"]
    assert files.get("python")
    components = (await setup["owner"].get(f"{scan}/components")).json()["items"]
    links = [c["location"]["url"] for c in components]
    print(url, files, links[:3])
    assert all(code_link in link for link in links)
    if links:
        async with httpx.AsyncClient(follow_redirects=True) as web:
            assert (await web.get(links[0].split("#")[0])).status_code == 200


@pytest.mark.skipif(os.environ.get("DBCL_LIVE_GITHUB") != "1", reason="set DBCL_LIVE_GITHUB=1")
async def test_live_public_github_scan(setup: dict[str, Any], app: Any) -> None:
    """Fetches this repository from the real GitHub API and analyses it."""
    repo_name = os.environ.get("DBCL_LIVE_GITHUB_REPO", "ayushkumar9122006/DBChangeLab")
    org_id, project_id = setup["org"]["id"], setup["project"]["id"]
    repos = f"{ORGS}/{org_id}/projects/{project_id}/repositories"
    resp = await setup["owner"].post(repos, json={"repository": repo_name})
    assert resp.status_code == 201, resp.text
    repo = resp.json()
    resp = await setup["owner"].post(
        f"{repos}/{repo['id']}/scans", json={"ref": os.environ.get("DBCL_LIVE_GITHUB_REF")}
    )
    job = resp.json()
    await execute_job(
        app.state.database,
        app.state.vault,
        app.state.connector_runtime,
        uuid.UUID(job["id"]),
        uuid.UUID(org_id),
    )
    done = (await setup["owner"].get(f"{ORGS}/{org_id}/jobs/{job['id']}")).json()
    assert done["status"] == "succeeded", (done.get("error"), done.get("result"))
    scan_url = f"{ORGS}/{org_id}/projects/{project_id}/scans/{done['result']['scan_id']}"
    targets = {
        (t["kind"], t["name"]) for t in (await setup["owner"].get(f"{scan_url}/targets")).json()
    }
    # The repository contains the demo application and the platform's own models.
    assert ("table", "products") in targets and ("collection", "product_reviews") in targets
    assert ("table", "background_jobs") in targets
