"""Celery application (the ``worker`` and ``scheduler`` process roles).

Celery is only the transport. From Phase 3 onward, job state visible to users is
kept in the internal database (``background_jobs``), so the broker is replaceable.
"""

from __future__ import annotations

from celery import Celery

from app.core.config import get_settings
from app.observability.logging import configure_logging

settings = get_settings()
configure_logging(settings.log_level, json=settings.log_json)

celery_app = Celery("dbchangelab", broker=settings.broker_url, include=["app.jobs.tasks"])
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_default_queue="default",
    task_soft_time_limit=300,
    task_time_limit=360,
    task_ignore_result=True,
    broker_connection_retry_on_startup=True,
    worker_hijack_root_logger=False,
    # Queues planned in the architecture: default, scan, experiment.
    task_routes={"app.jobs.tasks.*": {"queue": "default"}},
)
