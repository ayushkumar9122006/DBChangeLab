"""Prometheus metrics.

HTTP metrics live in the API processes (``PROMETHEUS_MULTIPROC_DIR`` merges several uvicorn
workers). Job outcomes happen in the worker, so it counts them in Redis, where the API
reads them together with the queue length.
"""

from __future__ import annotations

import os

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    multiprocess,
)
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings

_REGISTRY = CollectorRegistry()
_REQUESTS = Counter(
    "dbcl_http_requests_total",
    "HTTP requests",
    ["method", "route", "status"],
    registry=_REGISTRY,
)
_DURATION = Histogram(
    "dbcl_http_request_duration_seconds",
    "HTTP request duration",
    ["method", "route"],
    registry=_REGISTRY,
)
JOBS_KEY = "dbcl:metrics:jobs"
QUEUE = "default"


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def observe_request(method: str, route: str, status: int, seconds: float) -> None:
    _REQUESTS.labels(method, route, str(status)).inc()
    _DURATION.labels(method, route).observe(seconds)


async def record_job(settings: Settings, kind: str, status: str) -> None:
    """Best effort: a metrics failure never affects the job."""
    client = Redis.from_url(settings.redis_url.get_secret_value(), socket_timeout=2)
    try:
        await client.hincrby(JOBS_KEY, f"{kind}|{status}", 1)
    except RedisError:
        pass
    finally:
        await client.aclose()


async def render(settings: Settings) -> tuple[bytes, str]:
    registry = _REGISTRY
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
    body = generate_latest(registry)
    client = Redis.from_url(settings.broker_url, socket_timeout=2)
    try:
        depth = await client.llen(QUEUE)
        jobs = await client.hgetall(JOBS_KEY)
    except RedisError:
        lines = ["dbcl_broker_up 0"]
    else:
        lines = ["dbcl_broker_up 1", f"dbcl_queue_depth {depth}"]
        lines.append("# TYPE dbcl_jobs_executed_total counter")
        for field, count in sorted(jobs.items()):
            kind, _, status = _text(field).partition("|")
            lines.append(
                f'dbcl_jobs_executed_total{{kind="{kind}",status="{status}"}} {int(count)}'
            )
    finally:
        await client.aclose()
    return body + ("\n".join(lines) + "\n").encode(), CONTENT_TYPE_LATEST
