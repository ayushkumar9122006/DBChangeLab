from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.jobs.models import JobStatus


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    project_id: uuid.UUID | None
    kind: str
    status: JobStatus
    resource_type: str
    resource_id: uuid.UUID
    params: dict[str, Any]
    progress: float
    progress_message: str | None
    attempts: int
    max_attempts: int
    cancel_requested: bool
    error: dict[str, Any] | None
    result: dict[str, Any] | None
    created_by: uuid.UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    heartbeat_at: datetime | None
