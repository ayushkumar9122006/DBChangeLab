"""Core value types shared by every adapter."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class DatabaseFamily(StrEnum):
    RELATIONAL = "relational"
    DOCUMENT = "document"
    KEY_VALUE = "key_value"
    WIDE_COLUMN = "wide_column"
    SEARCH = "search"
    ANALYTICAL = "analytical"
    GRAPH = "graph"
    TIME_SERIES = "time_series"


class SupportStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    EXPERIMENTAL = "experimental"
    PLANNED = "planned"
    UNSUPPORTED = "unsupported"


class AccessMode(StrEnum):
    READ_ONLY = "read_only"
    READ_WRITE = "read_write"


class DriverInfo(BaseModel):
    package: str
    license: str
    version: str | None = None  # filled at runtime from installed metadata


class AdapterInfo(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    display_name: str
    family: DatabaseFamily
    engine: str
    derived_from: str | None = Field(
        None, description="Adapter whose protocol plumbing is reused (not the same engine)."
    )
    driver: DriverInfo
    query_languages: list[str]
    description: str
    documentation_url: str | None = None


class ServerInfo(BaseModel):
    engine: str
    version: str
    version_tuple: tuple[int, ...] = ()
    flavour: str | None = Field(None, description="Edition/distribution, e.g. 'mariadb', 'aurora'.")
    details: dict[str, Any] = Field(default_factory=dict)


class HealthReport(BaseModel):
    ok: bool
    latency_ms: float
    detail: str | None = None


class PermissionCheck(BaseModel):
    name: str
    granted: bool | None = Field(description="None when it could not be determined.")
    detail: str
    required_for: list[str] = Field(default_factory=list, description="Capability keys")
    remediation: str | None = None


class PermissionReport(BaseModel):
    account: str | None
    can_write: bool | None = Field(
        description="Whether the account itself can modify data or schema (None: unknown)."
    )
    checks: list[PermissionCheck] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def parse_version(text: str) -> tuple[int, ...]:
    """Leading dotted integers of a version string ('16.4 (Debian…)' -> (16, 4))."""
    parts: list[int] = []
    for token in text.strip().split()[0].split("."):
        digits = ""
        for ch in token:
            if ch.isdigit():
                digits += ch
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
        if len(digits) != len(token):
            break
    return tuple(parts)
