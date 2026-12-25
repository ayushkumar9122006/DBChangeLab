from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.assistant.explain import Kind, Topic


class AssistantStatusOut(BaseModel):
    provider_configured: bool
    enabled: bool
    model: str | None


class AssistantSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class ChangeQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_id: uuid.UUID
    topic: Topic


class AssistantQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_id: uuid.UUID
    question: str = Field(min_length=3, max_length=2000)


class AnswerStatementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: Kind
    text: str
    evidence: list[str]


class CitedEvidenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    section: str
    text: str
    link: str


class ProvenanceOut(BaseModel):
    source: str  # "rules" or "model"
    model: str | None
    prompt_version: str | None
    evidence_sha256: str
    evidence_items: int
    evidence_omitted: int


class AnswerOut(BaseModel):
    statements: list[AnswerStatementOut]
    evidence: list[CitedEvidenceOut]  # only what the statements cite
    provenance: ProvenanceOut


class DurationModelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    method: str
    status: str
    samples: int
    within_range: int
    error_factor: float | None
    corrected_error_factor: float | None
    correction: float | None
    minimum_samples: int
    verification_ids: list[str]
    first_deployed_at: str | None
    last_deployed_at: str | None
