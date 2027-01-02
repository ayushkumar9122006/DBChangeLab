"""The places code is fetched from, and links back to it.

A repository on GitHub is named ``owner/name``; one elsewhere carries its host,
``gitlab.com/group/project``. A GitHub owner cannot contain a dot, so a name always says where it
belongs. GitLab.com and Bitbucket.org are read anonymously when public, or with the repository's
own access token.
"""

from __future__ import annotations

import re
from base64 import b64encode
from collections.abc import Callable
from urllib.parse import quote

import httpx

from app.core.config import Settings
from app.source.github import NAME_RE, GithubClient, RepoInfo, split_full_name

GITLAB, BITBUCKET = "gitlab.com", "bitbucket.org"
HOSTS = {"gitlab": GITLAB, "bitbucket": BITBUCKET}


class GitlabClient(GithubClient):
    label = "GitLab"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(settings, transport)
        self.api = f"https://{GITLAB}/api/v4"

    def public_token(self) -> str | None:
        return None

    @staticmethod
    def _project(owner: str, name: str) -> str:
        return "/projects/" + quote(f"{owner}/{name}", safe="")

    async def repository(self, owner: str, name: str, token: str | None = None) -> RepoInfo:
        async with self._client(token) as client:
            data = await self._get_json(
                client, self._project(owner, name), f"Repository {owner}/{name}"
            )
        return RepoInfo(
            full_name=f"{GITLAB}/{data['path_with_namespace']}",
            external_id=int(data["id"]),
            default_branch=str(data.get("default_branch") or "main"),
            # An anonymous answer leaves the field out for what is not public in every respect.
            private=data.get("visibility", "public") != "public",
        )

    def _commit_path(self, owner: str, name: str, ref: str) -> tuple[str, str]:
        return f"{self._project(owner, name)}/repository/commits/{quote(ref, safe='')}", "id"

    def _archive_url(self, owner: str, name: str, sha: str) -> str:
        return f"{self.api}{self._project(owner, name)}/repository/archive.tar.gz?sha={sha}"


class BitbucketClient(GithubClient):
    label = "Bitbucket"

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(settings, transport)
        self.api = f"https://api.{BITBUCKET}/2.0"

    def _authorization(self, token: str) -> str:
        # "email:api_token" is Bitbucket's basic authentication; anything else is a bearer token.
        if ":" in token:
            return "Basic " + b64encode(token.encode()).decode()
        return f"Bearer {token}"

    def public_token(self) -> str | None:
        return None

    async def repository(self, owner: str, name: str, token: str | None = None) -> RepoInfo:
        path = f"/repositories/{quote(owner)}/{quote(name)}"
        async with self._client(token) as client:
            data = await self._get_json(client, path, f"Repository {owner}/{name}")
        return RepoInfo(
            full_name=f"{BITBUCKET}/{data['full_name']}",
            external_id=None,
            default_branch=str((data.get("mainbranch") or {}).get("name") or "main"),
            private=bool(data["is_private"]),
        )

    def _commit_path(self, owner: str, name: str, ref: str) -> tuple[str, str]:
        base = f"/repositories/{quote(owner)}/{quote(name)}"
        return f"{base}/commit/{quote(ref, safe='')}", "hash"

    def _archive_url(self, owner: str, name: str, sha: str) -> str:
        return f"https://{BITBUCKET}/{quote(owner)}/{quote(name)}/get/{sha}.tar.gz"


CLIENTS: dict[str, Callable[[Settings], GithubClient]] = {
    "gitlab": GitlabClient,
    "bitbucket": BitbucketClient,
}


def parse_repository(value: str) -> tuple[str, str, str]:
    """(provider, owner, name) of 'owner/name' or a repository URL; raises ValueError."""
    text = re.sub(r"^https?://(?:www\.)?", "", value.strip()).removesuffix(".git").strip("/")
    for provider, host in HOSTS.items():
        if not text.startswith(host + "/"):
            continue
        parts = text.removeprefix(host + "/").split("/")
        enough = len(parts) == 2 or (provider == "gitlab" and 2 < len(parts) <= 20)
        if not enough or any(not NAME_RE.match(p) or p in (".", "..") for p in parts):
            raise ValueError(f"Expected a {host} repository URL.")
        return provider, "/".join(parts[:-1]), parts[-1]
    owner, name = split_full_name(value)
    return "github", owner, name


def web_url(github_web_url: str, full_name: str) -> str:
    if full_name.startswith((GITLAB + "/", BITBUCKET + "/")):
        return f"https://{full_name}"
    return f"{github_web_url.rstrip('/')}/{full_name}"


def code_url(
    github_web_url: str, full_name: str, sha: str, path: str, line: int, end_line: int | None = None
) -> str:
    """The link to lines of a file at a commit, in the form its host understands."""
    base = web_url(github_web_url, full_name)
    last = end_line if end_line is not None and end_line > line else None
    if full_name.startswith(BITBUCKET + "/"):
        return f"{base}/src/{sha}/{path}#lines-{line}" + (f":{last}" if last else "")
    if full_name.startswith(GITLAB + "/"):
        return f"{base}/-/blob/{sha}/{path}#L{line}" + (f"-{last}" if last else "")
    return f"{base}/blob/{sha}/{path}#L{line}" + (f"-L{last}" if last else "")
