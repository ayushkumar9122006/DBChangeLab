"""Fixed-window rate limiting (Redis in deployed environments, memory in tests)."""

from __future__ import annotations

import time
from typing import Protocol

from redis.asyncio import Redis

from app.core.errors import RateLimited


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window_s: int) -> None:
        """Count one event; raise RateLimited if ``limit`` is exceeded in the window."""

    async def close(self) -> None: ...


class RedisRateLimiter:
    def __init__(self, client: Redis) -> None:
        self._redis = client

    async def hit(self, key: str, limit: int, window_s: int) -> None:
        bucket = int(time.time() // window_s)
        redis_key = f"dbcl:rl:{key}:{bucket}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(redis_key)
            pipe.expire(redis_key, window_s + 1)
            count, _ = await pipe.execute()
        if int(count) > limit:
            raise RateLimited(retry_after_s=window_s - int(time.time() % window_s))

    async def close(self) -> None:
        await self._redis.aclose()


class MemoryRateLimiter:
    def __init__(self) -> None:
        self._counts: dict[str, int] = {}

    async def hit(self, key: str, limit: int, window_s: int) -> None:
        bucket = f"{key}:{int(time.time() // window_s)}"
        self._counts[bucket] = self._counts.get(bucket, 0) + 1
        if self._counts[bucket] > limit:
            raise RateLimited(retry_after_s=window_s - int(time.time() % window_s))

    def reset(self) -> None:
        self._counts.clear()

    async def close(self) -> None:
        return None
