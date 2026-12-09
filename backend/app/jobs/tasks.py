from __future__ import annotations

from app.jobs.celery_app import celery_app


@celery_app.task(name="app.jobs.tasks.ping")
def ping() -> str:
    """Worker liveness probe used by deployment health checks."""
    return "pong"
