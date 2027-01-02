"""MongoDB adapter (PyMongo).

MongoDB has no server-enforced read-only session. Read-only operation relies on:
1. the account's roles (reported by the permission probe; a read-only role such as
   ``read`` is strongly recommended), and
2. the adapter guard: only ``find``, ``aggregate`` (without $out/$merge or server-side
   JavaScript) and an allow-list of read-only commands are exposed.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from pydantic import Field

from dbchangelab_connectors.document import mongodb_contracts
from dbchangelab_connectors.document.mongodb_discovery import CANONICALIZATION, discover_mongodb
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult, Session
from dbchangelab_connectors.sdk.capabilities import (
    CapabilityProfile,
    Condition,
    P,
    S,
    U,
    cap,
)
from dbchangelab_connectors.sdk.common import (
    ClientCertificateFields,
    Host,
    Pem,
    pem_field,
    port_field,
)
from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField, ui
from dbchangelab_connectors.sdk.contracts import CheckResult
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    AuthenticationFailed,
    ConnectionFailed,
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
    TlsError,
)
from dbchangelab_connectors.sdk.files import PrivateTempFiles
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    AdapterInfo,
    DatabaseFamily,
    DriverInfo,
    PermissionCheck,
    PermissionReport,
    ServerInfo,
    parse_version,
)


class AuthMechanism(StrEnum):
    DEFAULT = "DEFAULT"
    SCRAM_SHA_256 = "SCRAM-SHA-256"
    SCRAM_SHA_1 = "SCRAM-SHA-1"
    X509 = "MONGODB-X509"


class ReadPreference(StrEnum):
    PRIMARY = "primary"
    PRIMARY_PREFERRED = "primaryPreferred"
    SECONDARY = "secondary"
    SECONDARY_PREFERRED = "secondaryPreferred"
    NEAREST = "nearest"


class MongoConfig(ClientCertificateFields):
    host: Host
    port: int = port_field(27017)
    database: str = Field(
        min_length=1, max_length=63, title="Database", json_schema_extra=ui("Connection", 30)
    )
    srv: bool = Field(
        False,
        title="Find the servers by DNS (mongodb+srv)",
        description="The host is then the cluster's name; its servers, ports and replica set "
        "come from DNS, and the port above is not used.",
        json_schema_extra=ui("Connection", 35),
    )
    replica_set: str | None = Field(
        None,
        max_length=128,
        title="Replica set name",
        description="Leave empty for a direct connection to a single server or mongos.",
        json_schema_extra=ui("Connection", 40),
    )
    read_preference: ReadPreference = Field(
        ReadPreference.SECONDARY_PREFERRED,
        title="Read preference",
        json_schema_extra=ui("Connection", 50),
    )
    username: str | None = Field(
        None, max_length=255, title="Username", json_schema_extra=ui("Authentication", 10)
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    auth_source: str = Field(
        "admin",
        max_length=63,
        title="Authentication database",
        json_schema_extra=ui("Authentication", 30),
    )
    auth_mechanism: AuthMechanism = Field(
        AuthMechanism.DEFAULT, title="Mechanism", json_schema_extra=ui("Authentication", 40)
    )
    tls: bool = Field(True, title="Use TLS", json_schema_extra=ui("TLS", 10))
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap(
        "contracts.execute",
        P,
        "The rules run as aggregations on one collection. A missing field counts as null, and a "
        "field no document has is an error.",
    ),
    cap("connection.basic", S, "A server, a replica set, or a cluster found by DNS (mongodb+srv)."),
    cap("connection.tls", S, "Client certificates, also as the login (mechanism MONGODB-X509)."),
    cap("connection.timeouts", S),
    cap(
        "connection.read_only_session",
        P,
        "MongoDB has no read-only session mode. Writes are prevented only when the account's "
        "roles are read-only (checked by the permission probe) and by the adapter guard.",
        conditions=[
            Condition(
                kind="privilege",
                value="read-only roles",
                description="The account must not hold write actions.",
            )
        ],
    ),
    cap(
        "connection.read_only_guard",
        S,
        "Only find, aggregate without $out/$merge/server-side JavaScript, and allow-listed "
        "read-only commands are exposed.",
    ),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", S),
    cap("query.read", S),
    cap(
        "metadata.discovery",
        S,
        "Databases, collections (capped, time-series, clustered), views, indexes "
        "(including TTL, partial, text, geospatial, wildcard and hidden) and validation "
        "rules. Atlas Search indexes are not discovered yet.",
    ),
    cap(
        "metadata.sampling",
        S,
        "Field paths and BSON types inferred from a random $sample (default 100 documents "
        "per collection); values are never stored.",
    ),
    cap(
        "schema.snapshot",
        P,
        "Catalogs are not read in one consistent snapshot.",
    ),
    cap("schema.fingerprint", S, "Inferred document structure is not fingerprinted."),
    cap("schema.diff", S),
    cap(
        "engine.transactions",
        P,
        "Multi-document transactions need a replica set or "
        "sharded cluster (not a standalone server).",
        conditions=[
            Condition(
                kind="topology",
                value="replica_set|sharded",
                description="Not available on standalone servers.",
            )
        ],
    ),
    cap(
        "engine.transactional_ddl",
        U,
        "Index builds and most collection DDL cannot be rolled back in a transaction.",
    ),
)

READ_COMMANDS = frozenset(
    {
        "ping",
        "hello",
        "buildInfo",
        "connectionStatus",
        "listCollections",
        "listIndexes",
        "listDatabases",
        "dbStats",
        "count",
        "distinct",
        "collStats",
    }
)
_WRITE_ACTIONS = frozenset(
    {
        "insert",
        "update",
        "remove",
        "createCollection",
        "dropCollection",
        "createIndex",
        "dropIndex",
        "dropDatabase",
        "collMod",
        "renameCollectionSameDB",
        "convertToCapped",
        "createUser",
        "dropUser",
        "grantRole",
        "revokeRole",
        "createRole",
        "dropRole",
        "changeOwnPassword",
        "changePassword",
        "enableSharding",
        "shardCollection",
        "bypassDocumentValidation",
        "applyOps",
        "compact",
        "reIndex",
        "dropSearchIndex",
        "createSearchIndexes",
        "updateSearchIndex",
        "setFeatureCompatibilityVersion",
        "shutdown",
    }
)
_FORBIDDEN_OPERATORS = frozenset({"$out", "$merge", "$where", "$function", "$accumulator"})


def assert_read_only_pipeline(value: Any) -> None:
    """Walk filters/pipelines (including $lookup/$facet/$unionWith sub-pipelines)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _FORBIDDEN_OPERATORS:
                raise ReadOnlyViolation(f"operator {key} is not allowed")
            assert_read_only_pipeline(item)
    elif isinstance(value, list | tuple):
        for item in value:
            assert_read_only_pipeline(item)


def _map_error(exc: Exception) -> AdapterError:
    from pymongo import errors as e

    code = getattr(exc, "code", None)
    msg = str(getattr(exc, "_message", None) or exc)
    for marker in (
        ", full error:",
        " (configured timeouts",
        ", Timeout:",
        ", Topology Description",
    ):
        msg = msg.split(marker, maxsplit=1)[0]
    kw: dict[str, Any] = {
        "native_class": type(exc).__name__,
        "native_code": str(code) if code is not None else None,
    }
    if code == 18 or (isinstance(exc, e.OperationFailure) and "Authentication failed" in msg):
        return AuthenticationFailed("authentication failed", **kw)
    if isinstance(exc, e.ExecutionTimeout) or code == 50:
        return TimeoutExceeded("operation exceeded its time limit", **kw)
    if code == 13:
        return PermissionDenied(msg, **kw)
    if isinstance(exc, e.ConfigurationError):
        return ConnectionFailed(msg, retryable=False, **kw)
    if isinstance(exc, e.ServerSelectionTimeoutError | e.ConnectionFailure):
        lower = msg.lower()
        if "certificate" in lower or "ssl" in lower or "tls" in lower:
            return TlsError(msg, **kw)
        if isinstance(exc, e.NetworkTimeout) and not isinstance(exc, e.ServerSelectionTimeoutError):
            return TimeoutExceeded("network timeout", **kw)
        return ConnectionFailed(msg, **kw)
    return QueryError(msg, **kw)


def _srv_servers(host: str, timeout_s: int) -> list[tuple[str, int]]:
    """The servers DNS names for a mongodb+srv host."""
    import dns.exception
    import dns.resolver

    try:
        found = dns.resolver.resolve(f"_mongodb._tcp.{host}", "SRV", lifetime=timeout_s)
    except dns.exception.DNSException as exc:
        raise ConnectionFailed(
            f"DNS names no MongoDB servers for '{host}'", native_class=type(exc).__name__
        ) from None
    return [(str(r.target).rstrip("."), int(r.port)) for r in found]


class MongoSession(Session):
    config: MongoConfig

    def __init__(
        self, adapter: Adapter, config: MongoConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        from pymongo import MongoClient
        from pymongo import errors as e

        self._files = PrivateTempFiles()
        self._timeout_ms = min(config.operation_timeout_s, context.max_operation_timeout_s) * 1000
        kwargs: dict[str, Any] = {
            "host": config.host,
            "port": config.port,
            "appname": context.application_name,
            "connectTimeoutMS": config.connect_timeout_s * 1000,
            "serverSelectionTimeoutMS": config.connect_timeout_s * 1000,
            "socketTimeoutMS": self._timeout_ms + 5000,
            "readPreference": config.read_preference.value,
            "retryWrites": False,
            "tls": config.tls,
            "maxPoolSize": 2,
        }
        if config.srv:
            del kwargs["port"]
            kwargs["host"] = f"mongodb+srv://{config.host}/"
        if config.replica_set:
            kwargs["replicaSet"] = config.replica_set
        elif not config.srv:
            kwargs["directConnection"] = True
        if config.auth_mechanism is AuthMechanism.X509:
            kwargs["authMechanism"] = config.auth_mechanism.value
        elif config.username:
            kwargs["username"] = config.username
            kwargs["authSource"] = config.auth_source
            if config.password is not None:
                kwargs["password"] = config.password.get_secret_value()
            if config.auth_mechanism is not AuthMechanism.DEFAULT:
                kwargs["authMechanism"] = config.auth_mechanism.value
        if config.tls and (pem := config.client_pem()):
            kwargs["tlsCertificateKeyFile"] = self._files.write("client.pem", pem[0] + pem[1])
        if config.tls and config.ca_certificate:
            kwargs["tlsCAFile"] = self._files.write("ca.pem", config.ca_certificate)
        try:
            if config.srv:
                for host, port in _srv_servers(config.host, config.connect_timeout_s):
                    context.host_policy.check(host, port)
            else:
                context.host_policy.check(config.host, config.port)
            self._client: Any = MongoClient(**kwargs)
            self._db = self._client[config.database]
            self._hello = self._client.admin.command("hello")
            if config.username or config.auth_mechanism is AuthMechanism.X509:
                # Authentication is lazy in PyMongo; force it now for a clear error.
                self._client.admin.command("connectionStatus")
        except AdapterError:
            self.close()
            raise
        except e.PyMongoError as exc:
            self.close()
            raise _map_error(exc) from None

    # ----- guarded read operations -----
    def find(
        self,
        collection: str,
        filter: dict[str, Any] | None = None,
        *,
        projection: dict[str, Any] | None = None,
        sort: list[tuple[str, int]] | None = None,
        limit: int = 100,
    ) -> QueryResult:
        from pymongo import errors as e

        assert_read_only_pipeline(filter or {})
        limit = max(1, min(limit, 10000))
        try:
            cursor = self._db[collection].find(
                filter or {}, projection, sort=sort, limit=limit + 1, max_time_ms=self._timeout_ms
            )
            docs = list(cursor)
        except e.PyMongoError as exc:
            raise _map_error(exc) from None
        return QueryResult(
            columns=["document"], rows=[[d] for d in docs[:limit]], truncated=len(docs) > limit
        )

    def aggregate(
        self, collection: str, pipeline: list[dict[str, Any]], *, limit: int = 100
    ) -> QueryResult:
        from pymongo import errors as e

        assert_read_only_pipeline(pipeline)
        limit = max(1, min(limit, 10000))
        try:
            docs = list(
                self._db[collection].aggregate(
                    [*pipeline, {"$limit": limit + 1}], maxTimeMS=self._timeout_ms
                )
            )
        except e.PyMongoError as exc:
            raise _map_error(exc) from None
        return QueryResult(
            columns=["document"], rows=[[d] for d in docs[:limit]], truncated=len(docs) > limit
        )

    def command(self, name: str, value: Any = 1, **kwargs: Any) -> dict[str, Any]:
        if name not in READ_COMMANDS:
            raise ReadOnlyViolation(f"command '{name}' is not on the read-only allow-list")
        assert_read_only_pipeline(kwargs)
        return self._command(name, value, **kwargs)

    def _command(
        self, name: str, value: Any = 1, *, db: str | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        from pymongo import errors as e

        target = self._client[db] if db else self._db
        if name not in ("hello", "ping", "buildInfo", "connectionStatus"):
            kwargs.setdefault("maxTimeMS", self._timeout_ms)
        try:
            return dict(target.command(name, value, **kwargs))
        except e.PyMongoError as exc:
            raise _map_error(exc) from None

    def check_contract(
        self, table: str, rule: Any, *, sample_limit: int = 5, identify: Sequence[str] = ()
    ) -> CheckResult:
        return mongodb_contracts.evaluate_rule(
            self, table, rule, sample_limit=sample_limit, identify=identify
        )

    # ----- contract -----
    def server_info(self) -> ServerInfo:
        build = self._command("buildInfo")
        hello = self._hello
        if hello.get("msg") == "isdbgrid":
            topology = "sharded"
        elif hello.get("setName"):
            topology = "replica_set"
        else:
            topology = "standalone"
        flavour = None
        if "documentdb" in str(build.get("version", "")).lower():
            flavour = "documentdb"
        return ServerInfo(
            engine="mongodb",
            version=str(build.get("version")),
            version_tuple=tuple(build.get("versionArray", [])[:3])
            or parse_version(str(build.get("version"))),
            flavour=flavour,
            details={
                "topology": topology,
                "max_wire_version": hello.get("maxWireVersion"),
                "set_name": hello.get("setName"),
                "tls": self.config.tls,
                "storage_engines": build.get("storageEngines"),
            },
        )

    def ping(self) -> None:
        self._command("ping")

    def check_permissions(self) -> PermissionReport:
        status = self._command("connectionStatus", showPrivileges=True, db="admin")
        auth = status.get("authInfo", {})
        users = auth.get("authenticatedUsers", [])
        roles = [f"{r['role']}@{r['db']}" for r in auth.get("authenticatedUserRoles", [])]
        actions: set[str] = set()
        for priv in auth.get("authenticatedUserPrivileges", []):
            actions.update(priv.get("actions", []))
        if not users:
            # No authentication: on a server with access control disabled everything is
            # allowed.
            return PermissionReport(
                account=None,
                can_write=True,
                checks=[
                    PermissionCheck(
                        name="authentication",
                        granted=False,
                        detail="Connected without authentication; if access control is disabled "
                        "the connection can modify everything.",
                        remediation="Enable access control and use a read-only user.",
                    )
                ],
            )
        write = sorted(actions & _WRITE_ACTIONS)
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail=f"Authenticated with roles: {', '.join(roles) or 'none'}.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="find",
                granted="find" in actions,
                detail="Read documents.",
                required_for=["query.read"],
            ),
            PermissionCheck(
                name="listCollections",
                granted="listCollections" in actions,
                detail="List collections.",
                required_for=["metadata.discovery"],
            ),
            PermissionCheck(
                name="listIndexes",
                granted="listIndexes" in actions,
                detail="List indexes.",
                required_for=["metadata.discovery"],
            ),
            PermissionCheck(
                name="serverStatus",
                granted="serverStatus" in actions,
                detail="Server statistics (clusterMonitor role).",
                required_for=["workload.capture"],
            ),
            PermissionCheck(
                name="write_actions",
                granted=bool(write),
                detail=(
                    f"Write or administrative actions: {', '.join(write[:12])}"
                    f"{'…' if len(write) > 12 else ''}."
                    if write
                    else "No write actions."
                ),
                remediation="Use a user with only the 'read' role." if write else None,
            ),
        ]
        return PermissionReport(
            account=f"{users[0]['user']}@{users[0]['db']}", can_write=bool(write), checks=checks
        )

    def probe_capabilities(self) -> CapabilityProfile:
        profile = super().probe_capabilities()
        info = self.server_info()
        if info.details["topology"] == "standalone":
            profile = profile.with_override(
                cap(
                    "engine.transactions",
                    U,
                    "This server is standalone; transactions need a replica set.",
                )
            )
        if self.check_permissions().can_write:
            profile = profile.with_override(
                cap(
                    "connection.read_only_session",
                    U,
                    "This account holds write actions; only the adapter guard prevents writes.",
                )
            )
        if not self.config.tls:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    canonicalization_rules = CANONICALIZATION

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_mongodb(self, builder, monitor, default_database=self.config.database)

    def _close(self) -> None:
        try:
            client = getattr(self, "_client", None)
            if client is not None:
                client.close()
        finally:
            self._files.cleanup()


class MongoDBAdapter(Adapter):
    info = AdapterInfo(
        id="mongodb",
        display_name="MongoDB",
        family=DatabaseFamily.DOCUMENT,
        engine="mongodb",
        driver=DriverInfo(package="pymongo", license="Apache-2.0"),
        query_languages=["mongodb-query", "aggregation-pipeline"],
        description="MongoDB 6.0-8.0 via PyMongo.",
        documentation_url="https://www.mongodb.com/docs/manual/",
    )
    config_model = MongoConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> MongoSession:
        assert isinstance(config, MongoConfig)
        return MongoSession(self, config, mode, context)
