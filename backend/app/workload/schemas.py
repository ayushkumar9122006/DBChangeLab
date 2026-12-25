from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from dbchangelab_connectors.sdk.workload import IndexStat, QueryStat, TableStat
from pydantic import BaseModel, ConfigDict, Field


class CaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: uuid.UUID
    label: str = Field("", max_length=128)


class CaptureSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID
    label: str
    engine: str
    server_version: str
    stats_since: str | None
    query_count: int
    created_at: datetime


class RecommendationOut(BaseModel):
    kind: Literal["missing_index", "redundant_index", "function_on_column", "unused_index"]
    table: str
    confidence: Literal["low", "medium", "high"]
    problem: str
    evidence: list[str]
    change: str  # proposed, never applied
    benefit: str
    downside: str
    verification: str


class CaptureOut(CaptureSummaryOut):
    queries: list[QueryStat]
    tables: list[TableStat]
    indexes: list[IndexStat]
    limitations: list[str]
    recommendations: list[RecommendationOut]


class QueryChangeOut(BaseModel):
    fingerprint: str
    text: str
    change: Literal["regressed", "new", "improved", "not_seen", "unchanged", "too_few_calls"]
    base_mean_ms: float | None
    head_mean_ms: float | None
    head_calls: int


class WorkloadComparisonOut(BaseModel):
    interval: bool = Field(
        description="True: the later figures cover only what ran between the two captures."
    )
    items: list[QueryChangeOut]


class ExplainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(min_length=1, max_length=20000)
