from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.changes.schemas import AnalysisRequest

StatusLiteral = Literal["breaks", "risk", "unknown", "no_issue_found", "not_evaluated"]
VersionLiteral = Literal["old", "new"]
SchemaLiteral = Literal["old", "transitional", "new"]


class ApplicationIn(BaseModel):
    """One repository (deployed on its own schedule) and the scans that stand for its
    versions."""

    model_config = ConfigDict(extra="forbid")

    repository_id: uuid.UUID
    old_scan_id: uuid.UUID | None = Field(None, description="Default: the latest scan")
    new_scan_id: uuid.UUID | None = Field(None, description="Omit: not evaluated")


class CompatibilityRequest(AnalysisRequest):
    """The change (as for a change analysis) and the application versions."""

    applications: list[ApplicationIn] = Field(
        default_factory=list, max_length=10, description="Empty: every repository, latest scan"
    )

    @model_validator(mode="after")
    def _distinct(self) -> CompatibilityRequest:
        ids = [a.repository_id for a in self.applications]
        if len(ids) != len(set(ids)):
            raise ValueError("list each repository once")
        return self


class ScanVersionOut(BaseModel):
    scan_id: uuid.UUID
    ref: str
    commit_sha: str


class ApplicationOut(BaseModel):
    service: str
    old: ScanVersionOut
    new: ScanVersionOut | None
    unresolved_models: int = Field(
        description="Uses whose table is not known (dynamic names, unmapped models)"
    )


class SchemaVersionOut(BaseModel):
    version: SchemaLiteral
    description: str


class CellOut(BaseModel):
    status: StatusLiteral
    issues: int


class MatrixRowOut(BaseModel):
    service: str
    app_version: VersionLiteral
    cells: dict[SchemaLiteral, CellOut]


class RolloutStepOut(BaseModel):
    app_version: VersionLiteral
    schema_version: SchemaLiteral
    label: str
    status: StatusLiteral
    blocking_services: list[str]


class ScenarioOut(BaseModel):
    code: str
    title: str
    verdict: StatusLiteral
    steps: list[RolloutStepOut]
    background_jobs_at_risk: list[str]


class IssueOut(BaseModel):
    code: str
    severity: Literal["breaks", "risk"]
    message: str
    service: str
    app_version: VersionLiteral
    schema_version: SchemaLiteral
    table: str
    column: str | None
    component: str | None
    component_kind: str | None
    path: str
    line: int
    certainty: str
    url: str | None = None


class ReportSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID
    source_kind: str
    migration_path: str | None
    content_sha256: str
    engine: str
    recommended: str | None
    issue_count: int
    created_at: datetime


class ReportOut(ReportSummaryOut):
    snapshot_version: int
    applications: list[ApplicationOut]
    schema_versions: list[SchemaVersionOut]
    matrix: list[MatrixRowOut]
    scenarios: list[ScenarioOut]
    issues: list[IssueOut]  # capped; issue_count is the total
    existing_mismatches: list[str]
    expand: list[str]
    contract: list[str]
    sequence: list[str]
    problems: list[str]
    limitations: list[str]
