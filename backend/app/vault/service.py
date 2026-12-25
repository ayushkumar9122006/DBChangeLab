"""Encrypting and decrypting secrets with per-organization data keys."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ServiceUnavailable
from app.core.ids import uuid7
from app.vault.crypto import KEY_BYTES, KeyProvider, open_sealed, seal
from app.vault.models import OrgDataKey


@dataclass(frozen=True)
class SealedSecret:
    data_key_id: uuid.UUID
    ciphertext: bytes


def _dek_aad(org_id: uuid.UUID, key_id: uuid.UUID) -> bytes:
    return f"dbcl:v1:org-dek:{org_id}:{key_id}".encode()


def _secret_aad(org_id: uuid.UUID, record_id: uuid.UUID, key_id: uuid.UUID) -> bytes:
    return f"dbcl:v1:connection-secret:{org_id}:{record_id}:{key_id}".encode()


class Vault:
    def __init__(self, provider: KeyProvider | None) -> None:
        self._provider = provider

    @property
    def configured(self) -> bool:
        return self._provider is not None

    @property
    def keys(self) -> KeyProvider | None:
        """For the few secrets that belong to a user instead of an organization."""
        return self._provider

    def require_configured(self) -> None:
        self._require()

    def _require(self) -> KeyProvider:
        if self._provider is None:
            raise ServiceUnavailable(
                "Secret storage is not configured (DBCL_SECRETS_KEK is not set)."
            )
        return self._provider

    async def _active_key(self, db: AsyncSession, org_id: uuid.UUID) -> tuple[uuid.UUID, bytes]:
        provider = self._require()
        row = (
            await db.execute(
                select(OrgDataKey)
                .where(OrgDataKey.org_id == org_id, OrgDataKey.active.is_(True))
                .order_by(OrgDataKey.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            return row.id, provider.unwrap(row.kek_id, row.wrapped_key, _dek_aad(org_id, row.id))
        dek = os.urandom(KEY_BYTES)
        key = OrgDataKey(org_id=org_id, kek_id=provider.current_key_id)
        key.id = uuid7()
        key.wrapped_key = provider.wrap(dek, _dek_aad(org_id, key.id))
        db.add(key)
        await db.flush()
        return key.id, dek

    async def rewrap(self, db: AsyncSession, org_id: uuid.UUID) -> int:
        """Re-wrap this organization's data keys with the current KEK (after rotation).
        The secrets themselves are unchanged."""
        provider = self._require()
        rows = await db.scalars(
            select(OrgDataKey)
            .where(OrgDataKey.org_id == org_id, OrgDataKey.kek_id != provider.current_key_id)
            .with_for_update()
        )
        changed = 0
        for row in rows:
            aad = _dek_aad(org_id, row.id)
            dek = provider.unwrap(row.kek_id, row.wrapped_key, aad)
            row.wrapped_key = provider.wrap(dek, aad)
            row.kek_id = provider.current_key_id
            changed += 1
        return changed

    async def _key(self, db: AsyncSession, org_id: uuid.UUID, key_id: uuid.UUID) -> bytes:
        provider = self._require()
        row = (
            await db.execute(
                select(OrgDataKey).where(OrgDataKey.id == key_id, OrgDataKey.org_id == org_id)
            )
        ).scalar_one()
        return provider.unwrap(row.kek_id, row.wrapped_key, _dek_aad(org_id, row.id))

    async def encrypt(
        self, db: AsyncSession, org_id: uuid.UUID, record_id: uuid.UUID, secrets: dict[str, str]
    ) -> SealedSecret:
        key_id, dek = await self._active_key(db, org_id)
        plaintext = json.dumps(secrets, separators=(",", ":"), sort_keys=True).encode()
        return SealedSecret(key_id, seal(dek, plaintext, _secret_aad(org_id, record_id, key_id)))

    async def decrypt(
        self, db: AsyncSession, org_id: uuid.UUID, record_id: uuid.UUID, sealed: SealedSecret
    ) -> dict[str, str]:
        dek = await self._key(db, org_id, sealed.data_key_id)
        plaintext = open_sealed(
            dek, sealed.ciphertext, _secret_aad(org_id, record_id, sealed.data_key_id)
        )
        value = json.loads(plaintext)
        if not isinstance(value, dict):
            raise ValueError("unexpected secret payload")
        return {str(k): str(v) for k, v in value.items()}


def vault_from_settings(settings: Settings) -> Vault:
    from app.vault.crypto import provider_from_settings

    return Vault(
        provider_from_settings(
            settings.secrets_kek.get_secret_value() if settings.secrets_kek else None,
            settings.secrets_kek_id,
            settings.secrets_previous_keks.get_secret_value()
            if settings.secrets_previous_keks
            else None,
        )
    )
