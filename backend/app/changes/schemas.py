from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SeverityLiteral = Literal["critical", "high", "medium", "low", "info"]
RiskLiteral = Literal["critical", "high", "medium", "low", "none", "unknown"]
CertaintyLiteral = Literal["confirmed", "inferred", "uncertain"]
MAX_SQL_CHARS = 200_000


class AnalysisRequest(BaseModel):
    """Either a migration found by the latest scan of a repository, or SQL text."""

    model_config = ConfigDict(extra="forbid")

    connection_id: uuid.UUID
    repository_id: uuid.UUID | None = None
    path: str | None = Field(None, max_length=1000)
    sql: str | None = Field(None, min_length=1, max_length=MAX_SQL_CHARS)

    @model_validator(mode="after")
    def _one_source(self) -> AnalysisRequest:
        from_repository = self.repository_id is not None and self.path is not None
        if from_repository == (self.sql is not None) or (
            self.sql is not None and (self.repository_id or self.path)
        ):
            raise ValueError("give either repository_id and path, or sql")
        return self


class MigrationOut(BaseModel):
    path: str
    version: str | None
    revision: str | None
    head: bool
    operation_count: int | None = Field(description="None: this format is not analysed")


class ChainOut(BaseModel):
    tool: str
    directory: str
    problems: list[str]
    migrations: list[MigrationOut]  # oldest first


class RepositoryMigrationsOut(BaseModel):
    repository_id: uuid.UUID
    repository: str
    commit_sha: str
    needs_rescan: bool = Field(description="The scan predates migration analysis")
    chains: list[ChainOut]


class BehaviourOut(BaseModel):
    work: str
    lock: str | None
    blocks_reads: bool
    blocks_writes: bool
    algorithm: str | None
    note: str | None


class OperationOut(BaseModel):
    index: int
    kind: str
    line: int
    description: str
    table: str | None
    column: str | None
    status: Literal["applies", "already_applied", "conflict", "new_object", "unknown"]
    status_detail: str | None
    behaviour: BehaviourOut | None
    estimated_rows: int | None


class FindingOut(BaseModel):
    code: str
    severity: SeverityLiteral
    title: str
    detail: str
    recommendation: str | None
    operation: int | None
    confidence: Literal["high", "medium", "low"]
    evidence: list[str]


class ImpactItemOut(BaseModel):
    node_id: int
    kind: str
    label: str
    certainty: CertaintyLiteral
    direct: bool
    path: str | None
    line: int | None
    url: str | None = None
    edge_id: int | None


class ImpactOut(BaseModel):
    operation: int
    object: str
    node_id: int
    counts: dict[str, int]
    total: int
    items: list[ImpactItemOut]


class CheckOut(BaseModel):
    name: str
    status: Literal["ran", "partial", "skipped"]
    reason: str


class AnalysisSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID
    source_kind: Literal["repository", "sql"]
    migration_path: str | None
    content_sha256: str
    engine: str
    server_version: str | None
    analysis_version: str
    risk_level: RiskLiteral
    conclusive: bool
    finding_counts: dict[str, int]
    snapshot_id: uuid.UUID | None
    scan_id: uuid.UUID | None
    graph_id: uuid.UUID | None
    created_at: datetime


class AnalysisOut(AnalysisSummaryOut):
    snapshot_version: int | None
    graph_version: int | None
    checks: list[CheckOut]
    operations: list[OperationOut]
    findings: list[FindingOut]
    impact: list[ImpactOut]
    limitations: list[str]
