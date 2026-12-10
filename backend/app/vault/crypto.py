"""Envelope encryption primitives.

* A key-encryption key (KEK) is held by a ``KeyProvider`` (local key from
  configuration today; a cloud KMS can implement the same protocol).
* Each organization has its own 256-bit data-encryption key (DEK), stored only in
  wrapped (KEK-encrypted) form.
* Secrets are encrypted with the organization's DEK using AES-256-GCM. The
  associated data binds every ciphertext to its organization and record, so a
  ciphertext copied to another row or tenant fails to decrypt.
"""

from __future__ import annotations

import base64
import binascii
import os
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12
KEY_BYTES = 32


class DecryptionError(Exception):
    """Ciphertext could not be authenticated (wrong key, tampering or wrong context)."""


class KeyProvider(Protocol):
    current_key_id: str

    def wrap(self, dek: bytes, aad: bytes) -> bytes: ...

    def unwrap(self, key_id: str, wrapped: bytes, aad: bytes) -> bytes: ...


def seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def open_sealed(key: bytes, sealed: bytes, aad: bytes) -> bytes:
    if len(sealed) <= NONCE_BYTES:
        raise DecryptionError("ciphertext too short")
    try:
        return AESGCM(key).decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], aad)
    except InvalidTag:
        raise DecryptionError("ciphertext failed authentication") from None


def decode_key(value: str) -> bytes:
    try:
        key = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("key must be base64-encoded") from None
    if len(key) != KEY_BYTES:
        raise ValueError("key must be 32 bytes (256 bits)")
    return key


class LocalKeyProvider:
    """KEKs supplied through configuration (``DBCL_SECRETS_KEK``)."""

    def __init__(self, keys: dict[str, bytes], current_key_id: str) -> None:
        if current_key_id not in keys:
            raise ValueError("current key id has no key")
        self._keys = dict(keys)
        self.current_key_id = current_key_id

    def wrap(self, dek: bytes, aad: bytes) -> bytes:
        return seal(self._keys[self.current_key_id], dek, aad)

    def unwrap(self, key_id: str, wrapped: bytes, aad: bytes) -> bytes:
        key = self._keys.get(key_id)
        if key is None:
            raise DecryptionError(f"key-encryption key '{key_id}' is not configured")
        return open_sealed(key, wrapped, aad)

    def __repr__(self) -> str:
        return f"<LocalKeyProvider current={self.current_key_id} keys={len(self._keys)}>"


def provider_from_settings(
    kek: str | None, kek_id: str, previous: str | None
) -> LocalKeyProvider | None:
    if not kek:
        return None
    keys = {kek_id: decode_key(kek)}
    for item in (previous or "").split(","):
        if not item.strip():
            continue
        key_id, _, value = item.strip().partition(":")
        if not key_id or not value:
            raise ValueError("DBCL_SECRETS_PREVIOUS_KEKS entries must be 'id:base64'")
        keys[key_id] = decode_key(value)
    return LocalKeyProvider(keys, kek_id)
