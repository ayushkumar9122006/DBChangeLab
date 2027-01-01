"""Presto adapter. Presto and Trino share a protocol that differs in its header names; what
differs in the metadata tables is left out."""

from __future__ import annotations

from dbchangelab_connectors.analytical.trino import TrinoConfig, TrinoSession
from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, U, cap
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import AccessMode, AdapterInfo, DatabaseFamily, DriverInfo


class PrestoSession(TrinoSession):
    dialect = "presto"
    product = "Presto"
    header = "X-Presto"
    extended_metadata = False


class PrestoAdapter(Adapter):
    info = AdapterInfo(
        id="presto",
        display_name="Presto",
        family=DatabaseFamily.ANALYTICAL,
        engine="presto",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["sql"],
        description="Presto 0.295 over its HTTP API.",
        documentation_url="https://prestodb.io/docs/current/",
    )
    config_model = TrinoConfig
    declared_capabilities = CapabilityProfile.build(
        cap("connection.basic", S, "One catalog. Password authentication or none."),
        cap("connection.tls", S, "Client certificates are not configurable yet."),
        cap("connection.timeouts", S, "query_max_run_time and the client read timeout."),
        cap("connection.read_only_session", S, "Each statement runs in a READ ONLY transaction."),
        cap("connection.read_only_guard", S, "Also refuses functions that pass text to a source."),
        cap("server.version", S),
        cap("server.health", S),
        cap(
            "permissions.probe",
            P,
            "Presto does not list the rights of an account; EXPLAIN (TYPE VALIDATE) asks about "
            "some tables and executes nothing.",
        ),
        cap("query.read", S),
        cap("contracts.execute", S),
        cap(
            "metadata.discovery",
            P,
            "Schemas, tables, views, columns and, for table owners, table properties. Presto "
            "knows no keys or indexes; materialized views are not told apart.",
        ),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S, "Comparable between servers of the same version."),
        cap("schema.diff", S),
        cap("engine.transactions", U, "Depends on each catalog; not used."),
        cap("engine.transactional_ddl", U),
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> PrestoSession:
        assert isinstance(config, TrinoConfig)
        session = PrestoSession(self, config, mode, context)
        try:
            session.ping()
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
