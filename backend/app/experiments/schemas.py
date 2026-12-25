from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from dbchangelab_connectors.sdk.experiment import ExperimentResult, ExperimentSpec
from dbchangelab_connectors.sdk.rehearsal import RehearsalResult, RehearsalSpec
from pydantic import BaseModel, ConfigDict, Field


class ExperimentRequest(ExperimentSpec):
    model_config = ConfigDict(extra="forbid")

    connection_id: uuid.UUID
    label: str = Field("", max_length=128)
    authorized: bool = Field(
        description="You allow DBChangeLab to create a disposable copy of this database, apply "
        "the change to the copy and delete it."
    )


StatusLiteral = Literal["pending", "completed", "refused", "failed", "cancelled"]


class ExperimentSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID
    job_id: uuid.UUID | None
    label: str
    status: StatusLiteral
    cleaned: bool
    error: str | None
    created_at: datetime
    finished_at: datetime | None


class ExperimentOut(ExperimentSummaryOut):
    spec: ExperimentSpec
    result: ExperimentResult | None
    sandbox_name: str


class RehearsalRequest(RehearsalSpec):
    model_config = ConfigDict(extra="forbid")

    connection_id: uuid.UUID
    label: str = Field("", max_length=128)
    authorized: bool = Field(
        description="You allow DBChangeLab to create disposable copies of this database, inject "
        "the failure into a copy and delete them."
    )


class RehearsalOut(ExperimentSummaryOut):
    spec: RehearsalSpec
    result: RehearsalResult | None
    sandbox_name: str
