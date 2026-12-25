"""The adapter contract."""

from __future__ import annotations

import datetime as dt
import time
from abc import ABC, abstractmethod
from types import TracebackType
from typing import TYPE_CHECKING, Any, ClassVar, Self

from pydantic import BaseModel, Field

from dbchangelab_connectors.sdk.capabilities import CapabilityLevel, CapabilityProfile
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    ConfigurationError,
    UnsupportedOperation,
)
from dbchangelab_connectors.sdk.experiment import (
    ExperimentResult,
    ExperimentSpec,
    Monitor,
    unsupported,
)
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    DiscoveryOptions,
    ObjectLimitReached,
    Snapshot,
    SnapshotBuilder,
    schema_fingerprint,
)
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.redaction import redact_text
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    AdapterInfo,
    HealthReport,
    PermissionReport,
    ServerInfo,
)

if TYPE_CHECKING:  # the rehearsal module imports QueryResult from here
    from dbchangelab_connectors.sdk.rehearsal import (
        RehearsalContract,
        RehearsalResult,
        RehearsalSpec,
    )


class QueryResult(BaseModel):
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool = False


class Session(ABC):
    """An open connection. Always used as a context manager; ``close`` is idempotent."""

    def __init__(
        self, adapter: Adapter, config: ConnectionConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        self.adapter = adapter
        self.config = config
        self.mode = mode
        self.context = context
        self._closed = False

    @abstractmethod
    def server_info(self) -> ServerInfo: ...

    @abstractmethod
    def ping(self) -> None:
        """Cheapest possible round trip."""

    @abstractmethod
    def check_permissions(self) -> PermissionReport: ...

    @abstractmethod
    def _close(self) -> None: ...

    def health(self) -> HealthReport:
        start = time.perf_counter()
        self.ping()
        return HealthReport(ok=True, latency_ms=round((time.perf_counter() - start) * 1000, 2))

    def probe_capabilities(self) -> CapabilityProfile:
        """Effective capabilities for this connection. Override to lower levels based on
        version, privileges or configuration; never raise above the declared level."""
        return self.adapter.declared_capabilities

    # Engine-specific canonicalisation rules, recorded in every snapshot.
    canonicalization_rules: ClassVar[tuple[str, ...]] = ()

    def discover(
        self, options: DiscoveryOptions | None = None, monitor: DiscoveryMonitor | None = None
    ) -> Snapshot:
        """Discover the engine's native objects and return a fingerprinted snapshot.
        Read-only: runs on this (read-only) session only."""
        from dbchangelab_connectors import SDK_VERSION, __version__

        if self.adapter.declared_capabilities.level("metadata.discovery") is (
            CapabilityLevel.UNSUPPORTED
        ):
            raise UnsupportedOperation("this adapter does not implement metadata discovery")
        options = options or DiscoveryOptions()
        monitor = monitor or DiscoveryMonitor()
        started_at = dt.datetime.now(dt.UTC)
        start = time.perf_counter()
        monitor.step(0.0, "Reading server information")
        server = self.server_info()
        builder = SnapshotBuilder(options)
        scope: dict[str, Any] = {}
        try:
            scope = self._discover(builder, monitor)
        except ObjectLimitReached:
            scope = builder.scope
        monitor.step(1.0, "Discovery finished")
        return Snapshot(
            adapter_id=self.adapter.info.id,
            adapter_version=__version__,
            sdk_version=SDK_VERSION,
            engine=server.engine,
            server=server,
            scope=scope,
            options=options,
            canonicalization=list(self.canonicalization_rules),
            started_at=started_at,
            duration_ms=round((time.perf_counter() - start) * 1000, 2),
            complete=builder.complete,
            warnings=builder.warnings,
            limitations=builder.limitations,
            fingerprint=schema_fingerprint(self.adapter.info.id, builder.objects),
            objects=builder.objects,
        )

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        """Add objects to ``builder``; return the scope (what was inspected). Set
        ``builder.scope`` early so a snapshot stopped at the object limit keeps it."""
        raise UnsupportedOperation("this adapter does not implement metadata discovery")

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._close()

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def __repr__(self) -> str:  # never include configuration values
        return f"<{type(self).__name__} adapter={self.adapter.info.id} closed={self._closed}>"


class Adapter(ABC):
    info: ClassVar[AdapterInfo]
    config_model: ClassVar[type[ConnectionConfig]]
    declared_capabilities: ClassVar[CapabilityProfile]

    def parse_config(
        self, public: dict[str, Any], secrets: dict[str, str | None]
    ) -> ConnectionConfig:
        return self.config_model.from_parts(public, secrets)

    def open(
        self,
        config: ConnectionConfig,
        *,
        context: AdapterContext | None = None,
        mode: AccessMode = AccessMode.READ_ONLY,
    ) -> Session:
        if not isinstance(config, self.config_model):
            raise ConfigurationError("configuration model does not match the adapter")
        if mode is not AccessMode.READ_ONLY:
            # Write modes need the experiment safety framework (Phases 10-11).
            raise ConfigurationError("only read-only sessions are available")
        return self._open(config, context or AdapterContext(), mode)

    def run_rehearsal(
        self,
        config: ConnectionConfig,
        context: AdapterContext,
        spec: RehearsalSpec,
        contracts: list[RehearsalContract],
        monitor: Monitor,
        *,
        sandbox_name: str,
        leftovers: list[str],
        max_bytes: int,
    ) -> tuple[RehearsalResult, list[str]]:
        unsupported(self.info.id)
        raise AssertionError  # unreachable

    def run_experiment(
        self,
        config: ConnectionConfig,
        context: AdapterContext,
        spec: ExperimentSpec,
        monitor: Monitor,
        *,
        sandbox_name: str,
        leftovers: list[str],
        max_bytes: int,
    ) -> tuple[ExperimentResult, list[str]]:
        """Run on a disposable copy. Engines without an isolation method refuse."""
        unsupported(self.info.id)
        raise AssertionError  # unreachable

    @abstractmethod
    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> Session: ...


class ConnectionTestResult(BaseModel):
    ok: bool
    adapter_id: str
    duration_ms: float
    server: ServerInfo | None = None
    health: HealthReport | None = None
    permissions: PermissionReport | None = None
    capabilities: CapabilityProfile | None = None
    error: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)


def run_connection_test(
    adapter: Adapter, config: ConnectionConfig, context: AdapterContext | None = None
) -> ConnectionTestResult:
    """Open a read-only session and collect version, health, permissions and effective
    capabilities. Never raises; errors are normalised and redacted."""
    start = time.perf_counter()
    secrets = config.secret_values()
    result: dict[str, Any] = {}
    try:
        with adapter.open(config, context=context) as session:
            result["server"] = session.server_info()
            result["health"] = session.health()
            result["permissions"] = session.check_permissions()
            result["capabilities"] = session.probe_capabilities()
        ok, error = True, None
    except AdapterError as exc:
        ok, error = False, exc.to_dict()
    except Exception as exc:  # adapter bug: contain it, report it generically
        ok = False
        error = {
            "category": "adapter_internal_error",
            "message": type(exc).__name__,
            "retryable": False,
        }
    if error:
        error["message"] = redact_text(str(error.get("message", "")), secrets)
    perms: PermissionReport | None = result.get("permissions")
    warnings = list(perms.warnings) if perms else []
    if perms and perms.can_write:
        warnings.append(
            "The account can modify data or schema. DBChangeLab only reads, but a "
            "read-only account is strongly recommended."
        )
    return ConnectionTestResult(
        ok=ok,
        adapter_id=adapter.info.id,
        duration_ms=round((time.perf_counter() - start) * 1000, 2),
        error=error,
        warnings=warnings,
        **result,
    )
