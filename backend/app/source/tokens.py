"""The access token of a private GitLab or Bitbucket repository, kept encrypted.

It is write-only: it can be replaced or removed with the repository, never read back.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.source.models import SourceRepository
from app.vault.service import SealedSecret, Vault


def _record(repository_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(repository_id, "access-token")


async def store(db: AsyncSession, vault: Vault, repo: SourceRepository, token: str) -> None:
    sealed = await vault.encrypt(db, repo.org_id, _record(repo.id), {"token": token})
    repo.token_key_id, repo.token_ciphertext = sealed.data_key_id, sealed.ciphertext


async def read(db: AsyncSession, vault: Vault, repo: SourceRepository) -> str | None:
    if repo.token_key_id is None or repo.token_ciphertext is None:
        return None
    sealed = SealedSecret(repo.token_key_id, repo.token_ciphertext)
    return (await vault.decrypt(db, repo.org_id, _record(repo.id), sealed))["token"]
