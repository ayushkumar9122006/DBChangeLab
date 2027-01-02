"""GitHub REST client for repository metadata, commit resolution and archive download.

Two ways in:

- **Public repositories**: anonymous requests. Nothing to store, nothing to leak.
- **GitHub App** (private repositories): a short-lived app JWT (RS256, 9 minutes) is
  exchanged for an installation token restricted to the one repository being scanned
  and to ``contents: read``. Tokens are held in memory for one job and never stored or
  logged.

Installing the app is bound to an organization only after the installing user's OAuth
authorization proves that the user can see the installation (``GET /user/installations``);
the user token is discarded immediately.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
import uuid
from base64 import urlsafe_b64decode, urlsafe_b64encode
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import jwt

from app.core.config import Settings

OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
REF_RE = re.compile(r"^[A-Za-z0-9._/@+-]{1,255}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
API_VERSION = "2022-11-28"
STATE_TTL_S = 15 * 60


@dataclass
class GithubError(Exception):
    category: str  # not_found, access_denied, rate_limited, network_error, archive_too_large, configuration_error, invalid_input
    message: str
    retryable: bool = False
    retry_after_s: float | None = None  # when GitHub says how long to wait

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "category": self.category,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.retry_after_s is not None:
            out["retry_after_s"] = self.retry_after_s
        return out


def _rate_limit_wait(response: httpx.Response, now: float | None = None) -> float | None:
    """Seconds until GitHub accepts requests again, from ``retry-after`` (secondary
    limits) or ``x-ratelimit-reset`` (primary limit), if the response says."""
    headers = response.headers
    try:
        if "retry-after" in headers:
            return max(1.0, float(headers["retry-after"]))
        if "x-ratelimit-reset" in headers:
            return max(1.0, float(headers["x-ratelimit-reset"]) - (now or time.time()))
    except ValueError:
        return None
    return None


@dataclass(frozen=True)
class RepoInfo:
    full_name: str
    external_id: int | None
    default_branch: str
    private: bool


def split_full_name(value: str) -> tuple[str, str]:
    """'owner/name', or a github.com URL, to (owner, name); raises ValueError."""
    text = value.strip()
    text = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", text)
    text = text.removesuffix(".git").strip("/")
    parts = text.split("/")
    if len(parts) != 2 or not OWNER_RE.match(parts[0]) or not NAME_RE.match(parts[1]):
        raise ValueError("Expected 'owner/name' or a github.com repository URL.")
    if parts[1] in (".", ".."):
        raise ValueError("Invalid repository name.")
    return parts[0], parts[1]


def validate_ref(ref: str) -> str:
    if not REF_RE.match(ref) or ".." in ref or ref.startswith(("/", "-")) or ref.endswith("/"):
        raise ValueError("Invalid branch, tag or commit.")
    return ref


class GithubClient:
    """Also the base of the clients in ``providers.py``, which differ in their addresses."""

    label = "GitHub"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.api = settings.github_api_url.rstrip("/")
        self.web = settings.github_web_url.rstrip("/")
        self._transport = transport

    def _client(
        self, token: str | None = None, *, accept: str = "application/vnd.github+json"
    ) -> httpx.AsyncClient:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "dbchangelab-source-analysis",
        }
        if token:
            headers["Authorization"] = self._authorization(token)
        return httpx.AsyncClient(
            headers=headers,
            timeout=self.settings.github_request_timeout_s,
            transport=self._transport,
            follow_redirects=False,
        )

    def _authorization(self, token: str) -> str:
        return f"Bearer {token}"

    def public_token(self) -> str | None:
        """For public repositories only: the caller must refuse one that is private."""
        secret = self.settings.github_public_token
        return (secret.get_secret_value() or None) if secret else None

    # -- errors --------------------------------------------------------------------------
    def _raise_for(self, response: httpx.Response, what: str) -> None:
        if response.is_success:
            return
        status = response.status_code
        remaining = response.headers.get("x-ratelimit-remaining")
        if status == 429 or (
            status == 403 and (remaining == "0" or "retry-after" in response.headers)
        ):
            wait = _rate_limit_wait(response)
            when = f" Try again in about {max(1, round(wait / 60))} minute(s)." if wait else ""
            raise GithubError(
                "rate_limited", f"{self.label} API rate limit reached.{when}", True, wait
            )
        if status in (401, 403):
            raise GithubError("access_denied", f"{self.label} denied access to {what}.")
        if status == 404:
            raise GithubError("not_found", f"{what} was not found, or is not accessible.")
        if status >= 500:
            raise GithubError("network_error", f"{self.label} returned HTTP {status}.", True)
        raise GithubError(
            "invalid_input", f"{self.label} rejected the request for {what} (HTTP {status})."
        )

    async def _get_json(self, client: httpx.AsyncClient, path: str, what: str) -> Any:
        try:
            response = await client.get(self.api + path)
        except httpx.HTTPError as exc:
            raise GithubError(
                "network_error", f"Could not reach {self.label} ({type(exc).__name__}).", True
            ) from exc
        self._raise_for(response, what)
        return response.json()

    # -- repositories --------------------------------------------------------------------
    async def repository(self, owner: str, name: str, token: str | None = None) -> RepoInfo:
        async with self._client(token) as client:
            data = await self._get_json(
                client, f"/repos/{quote(owner)}/{quote(name)}", f"Repository {owner}/{name}"
            )
        return RepoInfo(
            full_name=str(data["full_name"]),
            external_id=int(data["id"]),
            default_branch=str(data["default_branch"]),
            private=bool(data["private"]),
        )

    def _commit_path(self, owner: str, name: str, ref: str) -> tuple[str, str]:
        """Where a ref is resolved, and the field of the answer that holds the commit."""
        return f"/repos/{quote(owner)}/{quote(name)}/commits/{quote(ref, safe='')}", "sha"

    def _archive_url(self, owner: str, name: str, sha: str) -> str:
        return f"{self.api}/repos/{quote(owner)}/{quote(name)}/tarball/{sha}"

    async def resolve_commit(
        self, owner: str, name: str, ref: str, token: str | None = None
    ) -> str:
        if SHA_RE.match(ref):
            return ref
        path, field = self._commit_path(owner, name, ref)
        async with self._client(token) as client:
            data = await self._get_json(client, path, f"Ref '{ref}'")
        sha = str(data.get(field, ""))
        if not SHA_RE.match(sha):
            raise GithubError("invalid_input", f"Could not resolve '{ref}' to a commit.")
        return sha

    async def download_archive(
        self, owner: str, name: str, sha: str, dest: Path, token: str | None = None
    ) -> str:
        """Stream the tarball of ``sha`` to ``dest``; returns its sha256. Enforces the size
        limit while downloading. Follows the one redirect GitHub issues to its archive host
        (without forwarding the token)."""
        limit = self.settings.source_archive_max_bytes
        url = self._archive_url(owner, name, sha)
        digest = hashlib.sha256()
        try:
            async with self._client(token) as client:
                response = await client.get(url)
                if response.status_code in (301, 302, 307, 308):
                    location = response.headers.get("location", "")
                    if not location.startswith("https://"):
                        raise GithubError("network_error", "Unexpected archive redirect.")
                    target_client = self._client(None, accept="*/*")
                else:
                    self._raise_for(response, f"Archive of {owner}/{name}@{sha[:12]}")
                    location = url
                    target_client = self._client(token, accept="*/*")
            async with target_client as client, client.stream("GET", location) as stream:
                self._raise_for(stream, f"Archive of {owner}/{name}@{sha[:12]}")
                declared = int(stream.headers.get("content-length") or 0)
                if declared > limit:
                    raise GithubError(
                        "archive_too_large", f"The repository archive exceeds {limit} bytes."
                    )
                size = 0
                with dest.open("wb") as fh:
                    async for chunk in stream.aiter_bytes(1 << 16):
                        size += len(chunk)
                        if size > limit:
                            raise GithubError(
                                "archive_too_large",
                                f"The repository archive exceeds {limit} bytes.",
                            )
                        digest.update(chunk)
                        fh.write(chunk)
        except httpx.HTTPError as exc:
            raise GithubError(
                "network_error", f"Archive download failed ({type(exc).__name__}).", True
            ) from exc
        return digest.hexdigest()

    # -- GitHub App ----------------------------------------------------------------------
    def _require_app(self) -> None:
        if not self.settings.github_app_configured:
            raise GithubError(
                "configuration_error", "The GitHub App is not configured on this server."
            )

    def app_jwt(self) -> str:
        self._require_app()
        assert self.settings.github_app_private_key is not None
        now = int(time.time())
        payload = {"iat": now - 60, "exp": now + 9 * 60, "iss": self.settings.github_app_id}
        return jwt.encode(
            payload, self.settings.github_app_private_key.get_secret_value(), algorithm="RS256"
        )

    async def installation(self, installation_id: int) -> dict[str, Any]:
        async with self._client(self.app_jwt()) as client:
            data: dict[str, Any] = await self._get_json(
                client, f"/app/installations/{installation_id}", "The GitHub App installation"
            )
        return data

    async def installation_token(self, installation_id: int, repository: str | None = None) -> str:
        """A token for one installation, narrowed to ``contents: read`` (and one repository
        when given). Valid for at most an hour; never stored."""
        body: dict[str, Any] = {"permissions": {"contents": "read", "metadata": "read"}}
        if repository:
            body["repositories"] = [repository]
        try:
            async with self._client(self.app_jwt()) as client:
                response = await client.post(
                    f"{self.api}/app/installations/{installation_id}/access_tokens", json=body
                )
        except httpx.HTTPError as exc:
            raise GithubError(
                "network_error", f"Could not reach GitHub ({type(exc).__name__}).", True
            ) from exc
        self._raise_for(response, "A token for the GitHub App installation")
        return str(response.json()["token"])

    async def installation_repositories(self, installation_id: int) -> list[dict[str, Any]]:
        token = await self.installation_token(installation_id)
        repos: list[dict[str, Any]] = []
        async with self._client(token) as client:
            for page in range(1, 11):  # at most 1000 repositories listed
                data = await self._get_json(
                    client,
                    f"/installation/repositories?per_page=100&page={page}",
                    "Installation repositories",
                )
                batch = data.get("repositories", [])
                repos.extend(batch)
                if len(batch) < 100:
                    break
        return repos

    def install_url(self, state: str) -> str:
        self._require_app()
        return f"{self.web}/apps/{quote(str(self.settings.github_app_slug))}/installations/new?state={quote(state)}"

    async def user_can_access_installation(self, code: str, installation_id: int) -> bool:
        """Exchange the OAuth code from the installation callback for a user token, check
        that the installation is among the user's installations, discard the token."""
        self._require_app()
        assert self.settings.github_app_client_secret is not None
        try:
            async with self._client(accept="application/json") as client:
                response = await client.post(
                    f"{self.web}/login/oauth/access_token",
                    data={
                        "client_id": self.settings.github_app_client_id,
                        "client_secret": self.settings.github_app_client_secret.get_secret_value(),
                        "code": code,
                    },
                )
        except httpx.HTTPError as exc:
            raise GithubError(
                "network_error", f"Could not reach GitHub ({type(exc).__name__}).", True
            ) from exc
        self._raise_for(response, "The OAuth code exchange")
        user_token = response.json().get("access_token")
        if not user_token:
            raise GithubError("access_denied", "GitHub did not accept the authorization code.")
        async with self._client(str(user_token)) as client:
            for page in range(1, 11):
                data = await self._get_json(
                    client,
                    f"/user/installations?per_page=100&page={page}",
                    "The user's installations",
                )
                batch = data.get("installations", [])
                if any(int(i.get("id", -1)) == installation_id for i in batch):
                    return True
                if len(batch) < 100:
                    break
        return False


# -- installation state (CSRF protection for the setup callback) ---------------------------
def _state_key(settings: Settings) -> bytes:
    assert settings.github_app_client_secret is not None
    return hashlib.sha256(
        b"dbcl-github-state:" + settings.github_app_client_secret.get_secret_value().encode()
    ).digest()


def make_state(
    settings: Settings, org_id: uuid.UUID, user_id: uuid.UUID, now: float | None = None
) -> str:
    expires = int((now or time.time()) + STATE_TTL_S)
    payload = f"{org_id}.{user_id}.{expires}".encode()
    sig = hmac.new(_state_key(settings), payload, hashlib.sha256).digest()
    return (
        urlsafe_b64encode(payload).decode().rstrip("=")
        + "."
        + urlsafe_b64encode(sig).decode().rstrip("=")
    )


def check_state(
    settings: Settings, state: str, org_id: uuid.UUID, user_id: uuid.UUID, now: float | None = None
) -> bool:
    try:
        raw_payload, raw_sig = state.split(".", 1)
        payload = urlsafe_b64decode(raw_payload + "=" * (-len(raw_payload) % 4))
        sig = urlsafe_b64decode(raw_sig + "=" * (-len(raw_sig) % 4))
        org, user, expires = payload.decode().split(".")
    except (ValueError, UnicodeDecodeError):
        return False
    expected = hmac.new(_state_key(settings), payload, hashlib.sha256).digest()
    return (
        hmac.compare_digest(sig, expected)
        and org == str(org_id)
        and user == str(user_id)
        and int(expires) >= (now or time.time())
    )
