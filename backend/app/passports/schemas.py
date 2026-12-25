from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class PassportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_id: uuid.UUID


class PassportSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    analysis_id: uuid.UUID
    sha256: str
    verdict: str | None
    outcome: str | None
    created_at: datetime


class PassportOut(PassportSummaryOut):
    document: dict[str, Any]
    unavailable: list[str]  # sections with no evidence
