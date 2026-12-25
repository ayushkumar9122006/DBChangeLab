from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

Outcome = Literal["pass", "warning", "fail", "inconclusive"]


class VerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assessment_id: uuid.UUID
    label: str = Field("", max_length=128)
    approved: bool = Field(description="You approve deploying this change.")
    override_block: bool = Field(False, description="Needed when the assessment says block.")


class VerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deployed_at: AwareDatetime
    actual_duration_s: float | None = Field(None, ge=0, le=10**7)
    error_rate_before_pct: float | None = Field(None, ge=0, le=100)
    error_rate_after_pct: float | None = Field(None, ge=0, le=100)


class CaptureRef(BaseModel):
    id: uuid.UUID
    created_at: datetime


class BaselineOut(BaseModel):
    snapshot: CaptureRef
    workload: CaptureRef | None
    contracts: CaptureRef | None


class OperationStateOut(BaseModel):
    operation: str
    state: Literal["applied", "not_applied", "unconfirmed"]


class DeployedQueryOut(BaseModel):
    text: str
    before_ms: float
    after_ms: float
    calls: int
    state: Literal["regressed", "improved", "similar"]


class QueriesOut(BaseModel):
    compared: list[DeployedQueryOut]
    regressed: int
    new_queries: int
    too_few_calls: int
    statistics_reset: bool


class ContractsOut(BaseModel):
    newly_violated: list[str]
    already_violated: list[str]
    not_checked: list[str]
    checked: int
    no_longer_run: int


class PredictionOut(BaseModel):
    verdict: str
    duration_s: list[float] | None
    actual_duration_s: float | None
    duration_result: Literal["below", "within", "above"] | None


class ErrorRateOut(BaseModel):
    before_pct: float
    after_pct: float
    increased: bool


class VerificationReasonOut(BaseModel):
    level: Literal["fail", "inconclusive", "warning"]
    detail: str


class VerificationRunOut(BaseModel):
    verified_at: datetime
    deployed_at: datetime
    outcome: Outcome
    reasons: list[VerificationReasonOut]
    operations: list[OperationStateOut]
    unexpected_changes: list[str]
    queries: QueriesOut | None
    contracts: ContractsOut | None
    error_rate: ErrorRateOut | None
    prediction: PredictionOut
    evidence: dict[str, CaptureRef]
    not_checked: list[str]


class VerificationSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID
    assessment_id: uuid.UUID
    label: str
    outcome: Outcome | None
    created_at: datetime


class VerificationOut(VerificationSummaryOut):
    baseline: BaselineOut
    runs: list[VerificationRunOut]  # oldest first
