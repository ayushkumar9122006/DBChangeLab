"""The adapter contract. Stable, versioned (``dbchangelab_connectors.SDK_VERSION``)."""

from dbchangelab_connectors.sdk.adapter import (
    Adapter,
    ConnectionTestResult,
    QueryResult,
    Session,
    run_connection_test,
)
from dbchangelab_connectors.sdk.capabilities import (
    CAPABILITY_CATALOG,
    CapabilityLevel,
    CapabilityProfile,
    CapabilityStatus,
    Condition,
)
from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField
from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy, HostPolicy
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    AdapterInfo,
    DatabaseFamily,
    DriverInfo,
    HealthReport,
    PermissionCheck,
    PermissionReport,
    ServerInfo,
    SupportStatus,
)

__all__ = [
    "CAPABILITY_CATALOG",
    "AccessMode",
    "Adapter",
    "AdapterContext",
    "AdapterError",
    "AdapterInfo",
    "CapabilityLevel",
    "CapabilityProfile",
    "CapabilityStatus",
    "Condition",
    "ConnectionConfig",
    "ConnectionTestResult",
    "DatabaseFamily",
    "DriverInfo",
    "FilesystemPolicy",
    "HealthReport",
    "HostPolicy",
    "PermissionCheck",
    "PermissionReport",
    "QueryResult",
    "SecretField",
    "ServerInfo",
    "Session",
    "SupportStatus",
    "run_connection_test",
]
