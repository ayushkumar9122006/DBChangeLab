from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from dbchangelab_connectors.sdk.contracts import Rule
from pydantic import BaseModel, ConfigDict, Field

SeverityLiteral = Literal["critical", "high", "medium", "low"]
VerdictLiteral = Literal["pass", "warning", "block", "inconclusive"]
OutcomeLiteral = Literal["passed", "violated", "measured", "error"]
TABLE_PATTERN = r"^[^\x00\\.]{1,128}(\.[^\x00\\.]{1,128})?$"


class VersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: SeverityLiteral = "high"
    description: str = Field("", max_length=2000)
    rule: Rule


class ContractIn(VersionIn):
    name: str = Field(min_length=1, max_length=128)
    table: str = Field(pattern=TABLE_PATTERN, description="table or schema.table, exact case")


class VersionOut(BaseModel):
    version: int
    severity: SeverityLiteral
    description: str
    rule: dict[str, Any]
    created_at: datetime


class ContractOut(BaseModel):
    id: uuid.UUID
    name: str
    table: str
    archived: bool
    current: VersionOut


class ContractDetailOut(ContractOut):
    versions: list[VersionOut]  # newest first


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: uuid.UUID
    contract_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=100, description="Empty: every active contract"
    )
    label: str = Field("", max_length=128, description="For example 'before migration'")
    samples: bool = Field(True, description="Store redacted sample rows of violations")


class ResultOut(BaseModel):
    contract_id: uuid.UUID
    name: str
    version: int
    severity: SeverityLiteral
    table: str
    rule: dict[str, Any]
    outcome: OutcomeLiteral
    total: int | None
    violations: int | None
    value: str | None
    samples: list[dict[str, Any]]
    statement: str | None
    error: str | None


class RunSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID
    label: str
    engine: str
    server_version: str
    verdict: VerdictLiteral
    counts: dict[str, int]
    created_at: datetime


class RunOut(RunSummaryOut):
    results: list[ResultOut]


ChangeLiteral = Literal[
    "newly_violated", "fixed", "worse", "better", "still_violated", "value_changed",
    "unchanged", "not_comparable",
]  # fmt: skip


class ComparedOut(BaseModel):
    contract_id: uuid.UUID
    name: str
    change: ChangeLiteral
    note: str | None
    base: ResultOut | None
    head: ResultOut | None


class ComparisonOut(BaseModel):
    base: RunSummaryOut
    head: RunSummaryOut
    items: list[ComparedOut]
