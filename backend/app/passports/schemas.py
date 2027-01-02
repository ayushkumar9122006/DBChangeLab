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
    signature: str | None
    signing_key_id: str | None
    verdict: str | None
    outcome: str | None
    created_at: datetime


class SigningKeyOut(BaseModel):
    algorithm: str
    key_id: str
    public_key: str
    signed_text: str


class PassportOut(PassportSummaryOut):
    document: dict[str, Any]
    unavailable: list[str]  # sections with no evidence
