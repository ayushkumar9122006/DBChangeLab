from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SnapshotRequest(BaseModel):
    """Discovery options. Every field is optional; defaults suit most databases."""

    namespaces: list[str] | None = Field(
        None,
        max_length=200,
        description="Restrict discovery (PostgreSQL schemas, MySQL/MongoDB databases).",
    )
    include_system: bool = False
    include_statistics: bool = True
    include_source: bool = True
    sample_documents: int = Field(100, ge=0, le=1000)
    sample_keys: int = Field(1000, ge=0, le=20000)


class SnapshotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    project_id: uuid.UUID
    connection_id: uuid.UUID
    job_id: uuid.UUID | None
    version: int
    adapter_id: str
    engine: str
    server_version: str
    fingerprint: str
    fingerprint_algorithm: str
    format_version: int
    complete: bool
    changed_from_previous: bool | None
    object_count: int
    kinds: dict[str, int]
    server: dict[str, Any]
    scope: dict[str, Any]
    options: dict[str, Any]
    canonicalization: list[str]
    warnings: list[str]
    limitations: list[str]
    adapter_version: str
    sdk_version: str
    started_at: datetime
    duration_ms: float
    created_by: uuid.UUID | None
    created_at: datetime


class SchemaObjectOut(BaseModel):
    key: str
    kind: str
    name: str
    path: list[str]
    parent_key: str | None
    origin: str = Field(description="'catalog' or 'inferred' (from sampled data)")
    fingerprint: str
    definition: dict[str, Any]
    details: dict[str, Any]
    statistics: dict[str, Any]
    children: int


class ObjectPage(BaseModel):
    items: list[SchemaObjectOut]
    next_cursor: str | None = None


class SnapshotRef(BaseModel):
    id: uuid.UUID
    connection_id: uuid.UUID
    version: int
    fingerprint: str
    server_version: str
    created_at: datetime
    complete: bool


class AttributeChangeOut(BaseModel):
    section: str
    attribute: str
    before: Any = None
    after: Any = None
    before_present: bool
    after_present: bool


class ObjectChangeOut(BaseModel):
    key: str
    kind: str
    path: list[str]
    parent_key: str | None
    origin: str
    change: str
    structural: bool
    attributes: list[AttributeChangeOut]


class DiffSummaryOut(BaseModel):
    added: int
    removed: int
    modified: int
    structural: int
    by_kind: dict[str, dict[str, int]] = Field(
        description="Per object kind, the number of added / removed / modified objects."
    )


class DiffOut(BaseModel):
    base: SnapshotRef
    target: SnapshotRef
    same_fingerprint: bool
    comparable: bool = Field(
        description="False when either snapshot is incomplete (object limit reached)."
    )
    summary: DiffSummaryOut
    total_changes: int
    truncated: bool
    changes: list[ObjectChangeOut]


class ScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interval_hours: int = Field(ge=1, le=720)


class ScheduleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    connection_id: uuid.UUID
    interval_hours: int
    next_run_at: datetime
    last_run_at: datetime | None
