"""Ed25519 signatures over the hash of a change passport.

The signed text is ``dbchangelab-passport-v1:`` followed by the document's SHA-256 in hex, so
anyone with the public key can check an export without this platform.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.core.config import Settings
from app.core.errors import ServiceUnavailable

PREFIX = "dbchangelab-passport-v1:"


@dataclass(frozen=True)
class Signer:
    private: Ed25519PrivateKey

    @property
    def public_bytes(self) -> bytes:
        return self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    @property
    def key_id(self) -> str:
        return hashlib.sha256(self.public_bytes).hexdigest()[:16]

    def sign(self, digest: str) -> str:
        return base64.b64encode(self.private.sign((PREFIX + digest).encode())).decode()


def signer(settings: Settings) -> Signer | None:
    """None when no key is configured: passports are then hashed but not signed."""
    secret = settings.passport_signing_key
    if secret is None or not secret.get_secret_value():
        return None
    try:
        raw = base64.b64decode(secret.get_secret_value(), validate=True)
        return Signer(Ed25519PrivateKey.from_private_bytes(raw))
    except (binascii.Error, ValueError) as exc:
        raise ServiceUnavailable("DBCL_PASSPORT_SIGNING_KEY is not a valid key.") from exc
