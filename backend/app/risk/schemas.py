from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EvidenceName = Literal[
    "application_impact", "workload", "compatibility", "contracts", "experiment", "rehearsal"
]
Verdict = Literal["pass", "warning", "block", "inconclusive"]
Range = tuple[float, float]
DEFAULT: list[EvidenceName] = ["application_impact", "workload", "compatibility", "contracts"]


class RiskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_id: uuid.UUID
    required_evidence: list[EvidenceName] = Field(
        default=DEFAULT,
        description="Without any of these the verdict cannot be pass.",
    )
    max_write_blocking_s: float | None = Field(None, ge=0, le=86400)


class ReasonOut(BaseModel):
    level: Literal["block", "inconclusive", "warning"]
    code: str
    detail: str


class RiskOperationOut(BaseModel):
    index: int
    description: str
    table: str | None
    work: str
    lock: str | None
    blocks_reads: bool
    blocks_writes: bool
    duration_s: Range | None
    basis: str
    extra_disk_bytes: Range | None
    table_bytes: int | None


class ExposureOut(BaseModel):
    table: str
    queries: int
    blocked_queries: int
    blocked_calls_per_s: float | None
    statements_waiting: Range | None


class UsedEvidenceOut(BaseModel):
    kind: str
    id: str
    created_at: str


class AssessmentSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID
    analysis_id: uuid.UUID
    verdict: Verdict
    risk: str
    confidence: Literal["high", "medium", "low"]
    created_at: datetime


class AssessmentOut(AssessmentSummaryOut):
    confidence_reasons: list[str]
    reasons: list[ReasonOut]
    duration_s: Range | None
    write_blocking_s: Range | None
    extra_disk_bytes: Range | None
    measured_size_change_bytes: int | None
    operations: list[RiskOperationOut]
    workload: list[ExposureOut]
    strategy: str
    recommendations: list[str]
    missing_evidence: list[str]
    required_evidence: list[str]
    max_write_blocking_s: float | None
    not_estimated: list[str]
    evidence: list[UsedEvidenceOut]
    assumptions: list[str]
