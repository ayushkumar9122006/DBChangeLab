"""Apache Cassandra adapter."""

from __future__ import annotations

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import AccessMode, AdapterInfo, DatabaseFamily, DriverInfo
from dbchangelab_connectors.wide_column.base import CqlConfig, CqlSession, cql_capabilities


class CassandraSession(CqlSession):
    engine = "cassandra"

    def _version(self, release_version: str) -> str:
        return release_version


class CassandraAdapter(Adapter):
    info = AdapterInfo(
        id="cassandra",
        display_name="Apache Cassandra",
        family=DatabaseFamily.WIDE_COLUMN,
        engine="cassandra",
        driver=DriverInfo(package="cassandra-driver", license="Apache-2.0"),
        query_languages=["cql"],
        description="Apache Cassandra 4.1 and 5.0 via the DataStax Python driver.",
        documentation_url="https://cassandra.apache.org/doc/",
    )
    config_model = CqlConfig
    declared_capabilities = cql_capabilities()

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> CassandraSession:
        assert isinstance(config, CqlConfig)
        return CassandraSession(self, config, mode, context)
