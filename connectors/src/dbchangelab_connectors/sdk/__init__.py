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
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryCancelled,
    DiscoveryMonitor,
    DiscoveryOptions,
    ObjectOrigin,
    SchemaObject,
    Snapshot,
    schema_fingerprint,
)
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy, HostPolicy
from dbchangelab_connectors.sdk.schema_diff import (
    AttributeChange,
    ChangeType,
    DiffSummary,
    ObjectChange,
    diff_objects,
    summarize,
)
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
    "AttributeChange",
    "CapabilityLevel",
    "CapabilityProfile",
    "CapabilityStatus",
    "ChangeType",
    "Condition",
    "ConnectionConfig",
    "ConnectionTestResult",
    "DatabaseFamily",
    "DiffSummary",
    "DiscoveryCancelled",
    "DiscoveryMonitor",
    "DiscoveryOptions",
    "DriverInfo",
    "FilesystemPolicy",
    "HealthReport",
    "HostPolicy",
    "ObjectChange",
    "ObjectOrigin",
    "PermissionCheck",
    "PermissionReport",
    "QueryResult",
    "SchemaObject",
    "SecretField",
    "ServerInfo",
    "Session",
    "Snapshot",
    "SupportStatus",
    "diff_objects",
    "run_connection_test",
    "schema_fingerprint",
    "summarize",
]
