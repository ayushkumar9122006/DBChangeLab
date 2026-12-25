"""Runs adapter operations (blocking native drivers) off the event loop.

A bounded thread pool caps concurrent outbound connections; an overall deadline
caps how long a request waits. Driver-level connect/operation timeouts bound how
long a worker thread can stay busy after the deadline.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from dbchangelab_connectors.sdk.adapter import Adapter, ConnectionTestResult, run_connection_test
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy, HostPolicy
from dbchangelab_connectors.sdk.registry import AdapterRegistry

from app.core.config import Settings


class ConnectorRuntime:
    def __init__(self, settings: Settings, registry: AdapterRegistry | None = None) -> None:
        self.settings = settings
        self.registry = registry or AdapterRegistry.discover()
        self.context = AdapterContext(
            host_policy=HostPolicy(tuple(settings.connection_blocked_networks)),
            # Shared by the file-based engines (SQLite and DuckDB).
            filesystem_policy=FilesystemPolicy(tuple(settings.sqlite_allowed_dirs)),
            application_name="dbchangelab",
            max_operation_timeout_s=settings.connection_operation_timeout_s,
        )
        self._executor = ThreadPoolExecutor(
            max_workers=settings.connection_test_concurrency, thread_name_prefix="dbcl-connector"
        )

    def disabled_reason(self, adapter_id: str) -> str | None:
        if adapter_id in {"sqlite", "duckdb"} and not self.settings.sqlite_allowed_dirs:
            return "File databases are disabled: no allowed directories are configured."
        return None

    async def test(self, adapter: Adapter, config: ConnectionConfig) -> ConnectionTestResult:
        loop = asyncio.get_running_loop()
        start = time.perf_counter()
        future = loop.run_in_executor(
            self._executor, run_connection_test, adapter, config, self.context
        )
        try:
            return await asyncio.wait_for(future, self.settings.connection_test_timeout_s)
        except TimeoutError:
            return ConnectionTestResult(
                ok=False,
                adapter_id=adapter.info.id,
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
                error={
                    "category": "timeout",
                    "message": "The connection test did not finish within "
                    f"{self.settings.connection_test_timeout_s} s.",
                    "retryable": True,
                },
            )

    def run[T](self, fn: Callable[[], T]) -> asyncio.Future[T]:
        """Run a blocking adapter operation on the bounded connector pool."""
        return asyncio.get_running_loop().run_in_executor(self._executor, fn)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
