"""Integration with real Redis (rate limiting) and Celery task wiring."""

from __future__ import annotations

import pytest
from redis.asyncio import Redis

from app.core.errors import RateLimited
from app.core.ratelimit import RedisRateLimiter
from tests.conftest import TEST_REDIS_URL


async def _redis_or_skip() -> Redis:
    client = Redis.from_url(TEST_REDIS_URL, socket_timeout=2)
    try:
        await client.ping()
    except Exception:  # pragma: no cover - depends on environment
        await client.aclose()
        pytest.skip("Redis not reachable at DBCL_TEST_REDIS_URL")
    return client


async def test_redis_rate_limiter() -> None:
    client = await _redis_or_skip()
    limiter = RedisRateLimiter(client)
    key = "test:limiter"
    await client.flushdb()
    for _ in range(3):
        await limiter.hit(key, limit=3, window_s=60)
    with pytest.raises(RateLimited) as exc:
        await limiter.hit(key, limit=3, window_s=60)
    assert 0 < exc.value.retry_after_s <= 60
    await client.flushdb()
    await limiter.close()


@pytest.mark.unit
def test_celery_ping_task_registered_and_runs_eagerly() -> None:
    from app.jobs.celery_app import celery_app
    from app.jobs.tasks import ping

    assert "app.jobs.tasks.ping" in celery_app.tasks
    assert ping.apply().get() == "pong"
