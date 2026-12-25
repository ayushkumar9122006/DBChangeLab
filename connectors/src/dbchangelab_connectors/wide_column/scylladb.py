"""ScyllaDB adapter."""

from __future__ import annotations

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import PermissionDenied
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import AccessMode, AdapterInfo, DatabaseFamily, DriverInfo
from dbchangelab_connectors.wide_column.base import CqlConfig, CqlSession, cql_capabilities


class ScyllaSession(CqlSession):
    engine = "scylladb"

    def _version(self, release_version: str) -> str:
        # system.local reports the Cassandra version it is compatible with.
        try:
            return str(self._execute("SELECT version FROM system.versions")[1][0][0])
        except PermissionDenied:
            return "unknown"


class ScyllaAdapter(Adapter):
    info = AdapterInfo(
        id="scylladb",
        display_name="ScyllaDB",
        family=DatabaseFamily.WIDE_COLUMN,
        engine="scylladb",
        driver=DriverInfo(package="cassandra-driver", license="Apache-2.0"),
        query_languages=["cql"],
        description="ScyllaDB 2025.1 via the DataStax Python driver.",
        documentation_url="https://docs.scylladb.com/",
    )
    config_model = CqlConfig
    declared_capabilities = cql_capabilities(
        "The server version is shown only if the role may SELECT from system.versions.",
        "Settings that exist only in ScyllaDB (tablets, CDC options) are not read.",
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> ScyllaSession:
        assert isinstance(config, CqlConfig)
        return ScyllaSession(self, config, mode, context)
