"""MariaDB adapter.

It speaks the MySQL protocol, so the session is the MySQL one, but MariaDB is its own
engine: catalog queries, capability declarations and verification are separate.
"""

from __future__ import annotations

from typing import Any

from dbchangelab_connectors.relational import mysql_experiment
from dbchangelab_connectors.relational.mysql import MySQLConfig, MySQLSession
from dbchangelab_connectors.relational.mysql_discovery import discover_mysql
from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, U, cap
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import ConfigurationError, UnsupportedOperation
from dbchangelab_connectors.sdk.experiment import ExperimentResult, ExperimentSpec, Monitor
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.rehearsal import (
    RehearsalContract,
    RehearsalResult,
    RehearsalSpec,
)
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    AdapterInfo,
    DatabaseFamily,
    DriverInfo,
    ServerInfo,
)
from dbchangelab_connectors.sdk.workload import WorkloadData

_CAPS = CapabilityProfile.build(
    cap("connection.basic", S),
    cap("connection.tls", S, "Client certificates are supported."),
    cap("connection.timeouts", S, "max_statement_time and the client read timeout."),
    cap("connection.read_only_session", S),
    cap(
        "connection.read_only_guard",
        S,
        "Side effects of stored functions called from SELECT cannot be detected statically; "
        "the read-only session rejects them.",
    ),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", P, "Privileges granted through roles are reported but not expanded."),
    cap("query.read", S),
    cap("contracts.execute", S),
    cap(
        "experiment.isolation",
        P,
        "Copies tables, rows and views to a disposable database. The account must only be able "
        "to change databases named dbcl_exp_...; triggers, routines and events are not copied.",
    ),
    cap("failure.injection", P, "Interrupted change and lock timeout, on a copy."),
    cap("plan.explain", S, "SELECT only; never ANALYZE."),
    cap(
        "metadata.discovery",
        P,
        "Databases, tables (partitioned and system-versioned), sequences, views, columns, "
        "indexes, foreign keys, CHECK constraints, routines, triggers and events. Only "
        "objects the account has privileges on are visible.",
    ),
    cap("schema.snapshot", P, "The data dictionary is not read in one consistent snapshot."),
    cap("schema.fingerprint", S),
    cap("schema.diff", S),
    cap("engine.transactions", S, "Only for transactional storage engines such as InnoDB."),
    cap("engine.transactional_ddl", U, "DDL causes an implicit commit."),
)


class MariaDBSession(MySQLSession):
    def _session_read_only(self) -> bool:
        # tx_read_only until MariaDB 11.1, which added transaction_read_only.
        rows = self._run_read(
            "SHOW SESSION VARIABLES WHERE Variable_name IN "
            "('tx_read_only', 'transaction_read_only')",
            None,
            2,
        ).rows
        return any(str(value).upper() == "ON" for _, value in rows)

    def collect_workload(self) -> WorkloadData:
        raise UnsupportedOperation("Workload capture is not implemented for MariaDB yet.")

    def server_info(self) -> ServerInfo:
        info = super().server_info()
        return info.model_copy(update={"engine": "mariadb", "flavour": None})

    def probe_capabilities(self) -> CapabilityProfile:
        # The base session's lowering for MariaDB servers behind the MySQL adapter does not
        # apply here; only an unencrypted connection lowers anything.
        profile = self.adapter.declared_capabilities
        if not self.server_info().details.get("ssl"):
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        info = self.server_info()
        with self._catalog() as fetch:
            return discover_mysql(
                fetch,
                builder,
                monitor,
                default_database=self.config.database,
                version=info.version_tuple,
                mariadb=True,
            )


class MariaDBAdapter(Adapter):
    info = AdapterInfo(
        id="mariadb",
        display_name="MariaDB",
        family=DatabaseFamily.RELATIONAL,
        engine="mariadb",
        driver=DriverInfo(package="PyMySQL", license="MIT"),
        query_languages=["sql"],
        description="MariaDB 10.11 and 11.4 via PyMySQL.",
        documentation_url="https://mariadb.com/kb/en/documentation/",
    )
    config_model = MySQLConfig
    declared_capabilities = _CAPS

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
        assert isinstance(config, MySQLConfig)
        return mysql_experiment.rehearse(
            self, config, context, spec, contracts, monitor,
            sandbox_name=sandbox_name, leftovers=leftovers, max_bytes=max_bytes,
        )  # fmt: skip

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
        assert isinstance(config, MySQLConfig)
        return mysql_experiment.run(
            self, config, context, spec, monitor,
            sandbox_name=sandbox_name, leftovers=leftovers, max_bytes=max_bytes,
        )  # fmt: skip

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> MariaDBSession:
        assert isinstance(config, MySQLConfig)
        session = MariaDBSession(self, config, mode, context)
        if session._flavour != "mariadb":
            session.close()
            raise ConfigurationError("This server is not MariaDB: use the MySQL connector.")
        return session
