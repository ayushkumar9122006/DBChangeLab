"""Hands job ids to the worker. Job state itself lives in ``background_jobs``."""

from __future__ import annotations

import uuid
from typing import Protocol


class JobDispatcher(Protocol):
    def enqueue(self, job_id: uuid.UUID, org_id: uuid.UUID, *, countdown: float = 0) -> None: ...


class CeleryDispatcher:
    def enqueue(self, job_id: uuid.UUID, org_id: uuid.UUID, *, countdown: float = 0) -> None:
        from app.jobs.tasks import run_job

        run_job.apply_async(args=(str(job_id), str(org_id)), countdown=countdown)


class RecordingDispatcher:
    """Collects enqueued jobs instead of sending them (tests and tools run them directly)."""

    def __init__(self) -> None:
        self.enqueued: list[tuple[uuid.UUID, uuid.UUID, float]] = []

    def enqueue(self, job_id: uuid.UUID, org_id: uuid.UUID, *, countdown: float = 0) -> None:
        self.enqueued.append((job_id, org_id, countdown))
