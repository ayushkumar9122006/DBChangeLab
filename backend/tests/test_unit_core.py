from __future__ import annotations

import itertools
import uuid

import pytest
from pydantic import ValidationError

from app.auth.permissions import ROLE_PERMISSIONS, ROLE_RANK, Permission, Role, has_permission
from app.core.config import Settings
from app.core.ids import uuid7
from app.core.redaction import REDACTED, redact, redact_text
from app.core.security import hash_password, hash_token, verify_password
from app.core.text import slugify

pytestmark = pytest.mark.unit


class TestUuid7:
    def test_version_and_variant(self) -> None:
        value = uuid7()
        assert value.version == 7
        assert value.variant == uuid.RFC_4122

    def test_monotonic_within_process(self) -> None:
        ids = [uuid7() for _ in range(5000)]
        assert ids == sorted(ids)
        assert len(set(ids)) == len(ids)


class TestRedaction:
    @pytest.mark.parametrize(
        ("raw", "leaked"),
        [
            ("postgresql://admin:s3cr3t-pw@db:5432/app", "s3cr3t-pw"),
            ("mongodb+srv://u:hunter2hunter2@cluster0.example.net/db", "hunter2hunter2"),
            ("connect failed password=topsecret host=x", "topsecret"),
            # Synthetic, non-functional values used to test redaction.
            ("api_key: 'abcd1234efgh'", "abcd1234efgh"),  # gitleaks:allow
            ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.e30.sig", "eyJhbGciOiJIUzI1NiJ9"),
            ("key AKIAABCDEFGHIJKLMNOP used", "AKIAABCDEFGHIJKLMNOP"),  # gitleaks:allow
            ("token ghp_" + "a" * 36, "ghp_" + "a" * 36),
            ("-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----", "MIIE"),
        ],
    )
    def test_patterns(self, raw: str, leaked: str) -> None:
        out = redact_text(raw)
        assert leaked not in out
        assert REDACTED in out

    def test_known_secrets(self) -> None:
        assert "zebra-42" not in redact_text("error near zebra-42", known_secrets=["zebra-42"])

    def test_structures_and_sensitive_keys(self) -> None:
        data = {
            "user": "alice",
            "password": "pw-value",
            "nested": [{"client_secret": "abc"}, "dsn postgresql://a:b1234@h/d"],
            "empty_token": None,
        }
        out = redact(data)
        assert out["user"] == "alice"
        assert out["password"] == REDACTED
        assert out["nested"][0]["client_secret"] == REDACTED
        assert "b1234" not in out["nested"][1]
        assert out["empty_token"] is None

    def test_does_not_touch_ordinary_text(self) -> None:
        text = "Created project payments-api in organization acme"
        assert redact_text(text) == text


class TestPasswords:
    def test_hash_and_verify(self) -> None:
        h = hash_password("a long enough password")
        assert h.startswith("$argon2id$")
        assert verify_password(h, "a long enough password")
        assert not verify_password(h, "wrong password")

    def test_missing_hash_never_verifies(self) -> None:
        assert not verify_password(None, "anything")

    def test_token_hash_is_sha256_hex(self) -> None:
        assert len(hash_token("x")) == 64


class TestPermissions:
    def test_roles_are_monotonic(self) -> None:
        ordered = sorted(Role, key=lambda r: ROLE_RANK[r])
        for lower, higher in itertools.pairwise(ordered):
            assert ROLE_PERMISSIONS[lower] <= ROLE_PERMISSIONS[higher]

    def test_viewer_is_read_only(self) -> None:
        assert has_permission(Role.VIEWER, Permission.PROJECT_READ)
        assert not has_permission(Role.VIEWER, Permission.PROJECT_CREATE)
        assert not has_permission(Role.VIEWER, Permission.AUDIT_READ)

    def test_maintainer_cannot_manage_members_or_delete(self) -> None:
        assert has_permission(Role.MAINTAINER, Permission.PROJECT_CREATE)
        assert not has_permission(Role.MAINTAINER, Permission.PROJECT_DELETE)
        assert not has_permission(Role.MAINTAINER, Permission.MEMBERS_MANAGE)


class TestSettings:
    def test_production_requires_secure_cookies(self) -> None:
        with pytest.raises(ValidationError):
            Settings(environment="production", cookie_secure=False)

    def test_production_requires_app_role(self) -> None:
        with pytest.raises(ValidationError):
            Settings(environment="production", database_app_role="")

    def test_file_secret(self, tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
        from pathlib import Path

        secret_file = Path(str(tmp_path)) / "db_url"
        secret_file.write_text("postgresql+asyncpg://u:p@h/db\n")
        # A directly set variable takes precedence over its *_FILE variant.
        monkeypatch.delenv("DBCL_DATABASE_URL", raising=False)
        monkeypatch.setenv("DBCL_DATABASE_URL_FILE", str(secret_file))
        assert Settings().database_url.get_secret_value() == "postgresql+asyncpg://u:p@h/db"

    def test_secret_not_in_repr(self) -> None:
        s = Settings(database_url="postgresql+asyncpg://u:verysecret@h/db")  # type: ignore[arg-type]
        assert "verysecret" not in repr(s)


def test_slugify() -> None:
    assert slugify("  Payments API (v2)! ") == "payments-api-v2"
    assert slugify("!!!") == "item"
