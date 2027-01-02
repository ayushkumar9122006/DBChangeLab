"""Push webhooks: a push to the default branch starts a scan.

The sender proves itself with the secret made for that one repository: GitHub and Bitbucket sign
the body with it, GitLab sends it along. Whatever is wrong, the answer is the same.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.source.models import SourceRepository
from app.vault.service import SealedSecret, Vault

MAX_BODY = 5 * 1024 * 1024


def secret_record(repository_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(repository_id, "push-webhook")


async def set_secret(db: AsyncSession, vault: Vault, repo: SourceRepository) -> str:
    secret = secrets.token_urlsafe(32)
    sealed = await vault.encrypt(db, repo.org_id, secret_record(repo.id), {"secret": secret})
    repo.webhook_key_id, repo.webhook_ciphertext = sealed.data_key_id, sealed.ciphertext
    return secret


async def read_secret(db: AsyncSession, vault: Vault, repo: SourceRepository) -> str | None:
    if repo.webhook_key_id is None or repo.webhook_ciphertext is None:
        return None
    sealed = SealedSecret(repo.webhook_key_id, repo.webhook_ciphertext)
    value: str = (await vault.decrypt(db, repo.org_id, secret_record(repo.id), sealed))["secret"]
    return value


def authentic(provider: str, secret: str, headers: Mapping[str, str], body: bytes) -> bool:
    if provider == "gitlab":
        given, expected = headers.get("x-gitlab-token", ""), secret
    else:
        name = "x-hub-signature-256" if provider == "github" else "x-hub-signature"
        given = headers.get(name, "")
        expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(given.encode(), expected.encode())


def pushed_branches(provider: str, headers: Mapping[str, str], body: bytes) -> set[str]:
    """Branches that got new commits; empty for any other event."""
    try:
        data: Any = json.loads(body)
        if provider == "bitbucket":
            if headers.get("x-event-key") != "repo:push":
                return set()
            return {
                str(c["new"]["name"])
                for c in data["push"]["changes"]
                if c.get("new") and c["new"].get("type") == "branch"
            }
        event = headers.get("x-github-event" if provider == "github" else "x-gitlab-event")
        ref, after = str(data.get("ref", "")), str(data.get("after", ""))
    except (ValueError, KeyError, TypeError, AttributeError):
        return set()
    if event not in ("push", "Push Hook") or not ref.startswith("refs/heads/"):
        return set()
    return set() if not after.strip("0") else {ref.removeprefix("refs/heads/")}
