from __future__ import annotations

import base64
import os

import pytest

from app.core.config import INSECURE_DEV_KEK, Settings
from app.vault.crypto import (
    DecryptionError,
    LocalKeyProvider,
    decode_key,
    open_sealed,
    provider_from_settings,
    seal,
)

pytestmark = pytest.mark.unit


def _key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def test_seal_roundtrip_and_aad_binding() -> None:
    key = os.urandom(32)
    sealed = seal(key, b"hunter2", b"org-a:conn-1")
    assert b"hunter2" not in sealed
    assert open_sealed(key, sealed, b"org-a:conn-1") == b"hunter2"
    with pytest.raises(DecryptionError):
        open_sealed(key, sealed, b"org-b:conn-1")  # moved to another tenant/record
    tampered = sealed[:-1] + bytes([sealed[-1] ^ 1])
    with pytest.raises(DecryptionError):
        open_sealed(key, tampered, b"org-a:conn-1")
    with pytest.raises(DecryptionError):
        open_sealed(os.urandom(32), sealed, b"org-a:conn-1")
    assert seal(key, b"x", b"a") != seal(key, b"x", b"a")  # random nonce


def test_key_rotation_keeps_old_keys_readable() -> None:
    old, new = _key(), _key()
    before = provider_from_settings(old, "k1", None)
    assert before is not None
    wrapped = before.wrap(b"d" * 32, b"aad")
    after = provider_from_settings(new, "k2", f"k1:{old}")
    assert after is not None and after.current_key_id == "k2"
    assert after.unwrap("k1", wrapped, b"aad") == b"d" * 32
    with pytest.raises(DecryptionError, match="not configured"):
        provider_from_settings(new, "k2", None).unwrap("k1", wrapped, b"aad")  # type: ignore[union-attr]


@pytest.mark.parametrize("value", ["not-base64!", base64.b64encode(b"short").decode()])
def test_invalid_keys_are_rejected(value: str) -> None:
    with pytest.raises(ValueError):
        decode_key(value)


def test_no_kek_means_no_provider() -> None:
    assert provider_from_settings(None, "k1", None) is None


def test_provider_repr_has_no_key_material() -> None:
    key = os.urandom(32)
    assert base64.b64encode(key).decode() not in repr(LocalKeyProvider({"a": key}, "a"))


def test_development_kek_refused_in_production() -> None:
    with pytest.raises(ValueError, match="development DBCL_SECRETS_KEK"):
        Settings(
            environment="production",
            secrets_kek=INSECURE_DEV_KEK,  # type: ignore[arg-type]
            database_app_role="dbchangelab_app",
            cookie_secure=True,
            rate_limit_backend="redis",
        )
