"""Redis adapter (redis-py).

Redis has no read-only session mode for primaries. Read-only operation relies on:
1. ACL rules of the account (a user restricted to ``+@read`` is strongly recommended),
2. the adapter guard: only allow-listed read-only commands can be sent.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from dbchangelab_connectors.key_value.redis_discovery import CANONICALIZATION, discover_redis
from dbchangelab_connectors.sdk.adapter import Adapter, Session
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
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    AuthenticationFailed,
    ConfigurationError,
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

MAX_MASTERS = 100


class RedisConfig(ClientCertificateFields):
    host: Host
    port: int = port_field(6379)
    db: int = Field(0, ge=0, le=15, title="Database number", json_schema_extra=ui("Connection", 30))
    sentinel_master: str | None = Field(
        None,
        max_length=255,
        title="Sentinel master name",
        description="Fill in when the host above is a Redis Sentinel: the server it names as "
        "master is used.",
        json_schema_extra=ui("Connection", 40),
    )
    sentinel_password: SecretField | None = Field(
        None,
        title="Sentinel password",
        description="Only if Sentinel itself asks for one.",
        json_schema_extra=ui("Authentication", 30),
    )
    cluster: bool = Field(
        False,
        title="Redis Cluster",
        description="The host above is one node of a cluster: all its masters are read. Use "
        "database 0.",
        json_schema_extra=ui("Connection", 50),
    )
    username: str | None = Field(
        None,
        max_length=255,
        title="Username (ACL)",
        description="Leave empty for the 'default' user.",
        json_schema_extra=ui("Authentication", 10),
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    tls: bool = Field(True, title="Use TLS", json_schema_extra=ui("TLS", 10))
    verify_hostname: bool = Field(
        True, title="Verify server host name", json_schema_extra=ui("TLS", 20)
    )
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        10, ge=1, le=120, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap(
        "connection.basic",
        S,
        "A single server, the master named by a Sentinel, or the masters of a Redis Cluster.",
    ),
    cap("connection.tls", S, "Client certificates are supported."),
    cap(
        "connection.timeouts",
        S,
        "Client-side socket timeouts; Redis has no server-side per-command timeout.",
    ),
    cap(
        "connection.read_only_session",
        P,
        "Redis has no read-only session mode on primaries. Writes are prevented only by the "
        "account's ACL rules and by the adapter guard.",
        conditions=[
            Condition(
                kind="privilege",
                value="+@read ACL",
                description="The account should be restricted to read commands.",
            )
        ],
    ),
    cap("connection.read_only_guard", S, "Only allow-listed read-only commands are sent."),
    cap("server.version", S),
    cap("server.health", S),
    cap(
        "permissions.probe",
        P,
        "Needs permission to run ACL GETUSER for the account itself; ACL rules are evaluated "
        "heuristically (categories and explicit commands, not key patterns).",
    ),
    cap("query.read", S, "Bounded: SCAN-family commands only, no KEYS."),
    cap(
        "metadata.discovery",
        P,
        "Redis has no schema. Discovered natively: the logical database, eviction and "
        "persistence settings (from INFO), modules and Redis Functions libraries (7.0+, "
        "needs FUNCTION LIST permission).",
    ),
    cap(
        "metadata.sampling",
        S,
        "Key patterns, data structure types, expiry use and memory usage inferred from a "
        "bounded SCAN; key names and values are never stored.",
    ),
    cap("schema.snapshot", P, "Server state is not read atomically; patterns are sampled."),
    cap(
        "schema.fingerprint",
        P,
        "Only settings, modules and function libraries are fingerprinted; inferred key "
        "patterns are not.",
    ),
    cap("schema.diff", S),
    cap("engine.transactions", U, "MULTI/EXEC executes atomically but has no rollback."),
    cap("engine.transactional_ddl", U, "Not applicable: Redis has no schema."),
)

# Read-only commands (with sub-commands where relevant) the guard lets through.
READ_COMMANDS = frozenset(
    {
        "PING",
        "ECHO",
        "TIME",
        "DBSIZE",
        "INFO",
        "TYPE",
        "EXISTS",
        "TTL",
        "PTTL",
        "EXPIRETIME",
        "PEXPIRETIME",
        "STRLEN",
        "GET",
        "MGET",
        "GETRANGE",
        "BITCOUNT",
        "BITPOS",
        "GETBIT",
        "HGET",
        "HMGET",
        "HGETALL",
        "HKEYS",
        "HVALS",
        "HLEN",
        "HEXISTS",
        "HSTRLEN",
        "HSCAN",
        "HRANDFIELD",
        "LRANGE",
        "LLEN",
        "LINDEX",
        "LPOS",
        "SMEMBERS",
        "SCARD",
        "SISMEMBER",
        "SMISMEMBER",
        "SRANDMEMBER",
        "SSCAN",
        "SINTER",
        "SUNION",
        "SDIFF",
        "SINTERCARD",
        "ZRANGE",
        "ZRANGEBYSCORE",
        "ZREVRANGE",
        "ZREVRANGEBYSCORE",
        "ZRANGEBYLEX",
        "ZCARD",
        "ZSCORE",
        "ZMSCORE",
        "ZRANK",
        "ZREVRANK",
        "ZCOUNT",
        "ZLEXCOUNT",
        "ZSCAN",
        "ZRANDMEMBER",
        "XLEN",
        "XRANGE",
        "XREVRANGE",
        "SCAN",
        "SORT_RO",
        "GEOPOS",
        "GEODIST",
        "GEOHASH",
        "GEOSEARCH",
        "LCS",
        "SUBSTR",
        "MEMORY USAGE",
        "OBJECT ENCODING",
        "OBJECT FREQ",
        "OBJECT IDLETIME",
        "OBJECT REFCOUNT",
        "XINFO STREAM",
        "XINFO GROUPS",
        "XINFO CONSUMERS",
        "ACL WHOAMI",
        "COMMAND COUNT",
        "COMMAND INFO",
        "CLIENT ID",
        "CLIENT GETNAME",
    }
)
_CONTAINER_COMMANDS = frozenset({"MEMORY", "OBJECT", "XINFO", "ACL", "COMMAND", "CLIENT"})
# ZRANGE ... STORE does not exist (ZRANGESTORE is separate), but reject options that
# would turn a read into a write anywhere.
_FORBIDDEN_ARGS = frozenset({"STORE", "STOREDIST"})
_WRITE_CATEGORIES = frozenset({"+@all", "allcommands", "+@write", "+@admin", "+@dangerous"})
_WRITE_COMMANDS = frozenset(
    {
        "set",
        "del",
        "unlink",
        "hset",
        "hdel",
        "lpush",
        "rpush",
        "lpop",
        "rpop",
        "sadd",
        "srem",
        "zadd",
        "zrem",
        "incr",
        "decr",
        "expire",
        "persist",
        "rename",
        "flushdb",
        "flushall",
        "xadd",
        "xdel",
        "config",
        "eval",
        "evalsha",
        "fcall",
        "function",
        "script",
        "restore",
        "migrate",
        "move",
        "copy",
        "setex",
        "mset",
        "append",
        "getdel",
        "getex",
        "sort",
        "debug",
    }
)


def assert_read_only_command(args: tuple[Any, ...]) -> str:
    if not args:
        raise ReadOnlyViolation("empty command")
    name = str(args[0]).upper()
    if name in _CONTAINER_COMMANDS:
        if len(args) < 2:
            raise ReadOnlyViolation(f"'{name}' needs a sub-command")
        name = f"{name} {str(args[1]).upper()}"
    if name not in READ_COMMANDS:
        raise ReadOnlyViolation(f"command '{name}' is not on the read-only allow-list")
    if any(
        isinstance(a, str | bytes)
        and str(a if isinstance(a, str) else a.decode(errors="replace")).upper() in _FORBIDDEN_ARGS
        for a in args[1:]
    ):
        raise ReadOnlyViolation("STORE options are not allowed")
    return name


def _map_error(exc: Exception) -> AdapterError:
    from redis import exceptions as e

    msg = str(exc)
    kw: dict[str, Any] = {"native_class": type(exc).__name__}
    if isinstance(exc, e.AuthenticationError) or "WRONGPASS" in msg or "invalid password" in msg:
        return AuthenticationFailed("authentication failed", **kw)
    if isinstance(exc, e.NoPermissionError) or msg.startswith("NOPERM"):
        return PermissionDenied(msg, **kw)
    if isinstance(exc, e.TimeoutError):
        return TimeoutExceeded("operation timed out", **kw)
    if isinstance(exc, e.ConnectionError):
        lower = msg.lower()
        if "ssl" in lower or "certificate" in lower or "tls" in lower:
            return TlsError(msg, **kw)
        return ConnectionFailed(msg, **kw)
    if msg.startswith("READONLY"):
        return ReadOnlyViolation(msg, **kw)
    return QueryError(msg, **kw)


class RedisSession(Session):
    config: RedisConfig

    def __init__(
        self, adapter: Adapter, config: RedisConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        import redis
        from redis import exceptions as e
        from redis.backoff import NoBackoff
        from redis.retry import Retry

        self._files = PrivateTempFiles()
        timeout = min(config.operation_timeout_s, context.max_operation_timeout_s)
        kwargs: dict[str, Any] = {
            "host": config.host,
            "port": config.port,
            "db": config.db,
            "socket_connect_timeout": config.connect_timeout_s,
            "socket_timeout": timeout,
            "client_name": context.application_name,
            # No automatic retries: a timeout must surface as a timeout, not be multiplied.
            "retry": Retry(NoBackoff(), 0),
            "decode_responses": True,
            "ssl": config.tls,
        }
        if config.username:
            kwargs["username"] = config.username
        if config.password is not None:
            kwargs["password"] = config.password.get_secret_value()
        if config.tls:
            kwargs["ssl_cert_reqs"] = "required"
            kwargs["ssl_check_hostname"] = config.verify_hostname
            if config.ca_certificate:
                kwargs["ssl_ca_data"] = config.ca_certificate
            if pem := config.client_pem():
                kwargs["ssl_certfile"] = self._files.write("client.pem", pem[0])
                kwargs["ssl_keyfile"] = self._files.write("client.key", pem[1])
        self._masters: dict[tuple[str, int], Any] = {}
        try:
            context.host_policy.check(config.host, config.port)
            if config.cluster and (config.db or config.sentinel_master):
                raise ConfigurationError("A Redis Cluster has only database 0 and no Sentinel.")
            if config.sentinel_master:
                host, port = self._ask_sentinel(kwargs)
                context.host_policy.check(host, port)
                kwargs |= {"host": host, "port": port}
            self._client: Any = redis.Redis(**kwargs)
            self._client.ping()
            if config.cluster:
                self._open_masters(kwargs, context)
        except AdapterError:
            self.close()
            raise
        except e.RedisError as exc:
            self.close()
            raise _map_error(exc) from None

    def _ask_sentinel(self, kwargs: dict[str, Any]) -> tuple[str, int]:
        import redis

        password = self.config.sentinel_password
        login = {"username": None, "password": password.get_secret_value() if password else None}
        with redis.Redis(**(kwargs | login | {"db": 0})) as sentinel:
            found = sentinel.execute_command(
                "SENTINEL", "GET-MASTER-ADDR-BY-NAME", self.config.sentinel_master
            )
        if not found:
            raise ConnectionFailed(f"Sentinel knows no master '{self.config.sentinel_master}'")
        return str(found[0]), int(found[1])

    def _open_masters(self, kwargs: dict[str, Any], context: AdapterContext) -> None:
        """A client for each master the cluster names, each address checked like the first."""
        import redis

        if self._client.info("server").get("redis_mode") != "cluster":
            raise ConfigurationError("This server is not part of a Redis Cluster.")
        for _, _, master, *_ in self._client.execute_command("CLUSTER SLOTS"):
            # An empty host means the address the question was sent to.
            address = (str(master[0] or kwargs["host"]), int(master[1]))
            if address not in self._masters:
                if len(self._masters) >= MAX_MASTERS:
                    raise ConfigurationError(f"More than {MAX_MASTERS} masters are not supported.")
                context.host_policy.check(*address)
                node = redis.Redis(**(kwargs | {"host": address[0], "port": address[1]}))
                self._masters[address] = node
                node.ping()
        if not self._masters:
            raise ConnectionFailed("The cluster serves no hash slots yet.")

    def nodes(self) -> list[Any]:
        """The clients that hold data."""
        return list(self._masters.values()) or [self._client]

    def command(self, *args: Any) -> Any:
        assert_read_only_command(args)
        return self._raw(*args)

    def _raw(self, *args: Any, node: Any = None) -> Any:
        from redis import exceptions as e

        try:
            try:
                return (node or self._client).execute_command(*args)
            except e.MovedError as moved:  # another master holds the key
                other = self._masters.get((moved.host, moved.port))
                if other is None:
                    raise
                return other.execute_command(*args)
        except e.RedisError as exc:
            raise _map_error(exc) from None

    def server_info(self) -> ServerInfo:
        info = self._raw("INFO", "server")
        flavour = "valkey" if info.get("server_name") == "valkey" else None
        version = str(info.get("valkey_version") or info.get("redis_version"))
        return ServerInfo(
            engine="redis",
            version=str(info.get("redis_version")),
            version_tuple=parse_version(str(info.get("redis_version"))),
            flavour=flavour,
            details={
                "mode": info.get("redis_mode"),
                "tls": self.config.tls,
                "server_version": version,
            },
        )

    def ping(self) -> None:
        self._raw("PING")

    def check_permissions(self) -> PermissionReport:
        try:
            whoami = str(self._raw("ACL", "WHOAMI"))
        except PermissionDenied:
            whoami = self.config.username or "default"
        try:
            acl = self._raw("ACL", "GETUSER", whoami)
        except PermissionDenied:
            return PermissionReport(
                account=whoami,
                can_write=None,
                checks=[
                    PermissionCheck(
                        name="connect",
                        granted=True,
                        detail="Connected and authenticated.",
                        required_for=["connection.basic"],
                    ),
                    PermissionCheck(
                        name="acl_getuser",
                        granted=False,
                        detail="The account cannot read its own ACL rules, so write access "
                        "could not be determined.",
                        remediation="Allow 'ACL GETUSER' or check the rules manually.",
                    ),
                ],
                warnings=["Write access of this account could not be determined."],
            )
        rules = acl.get("commands", "") if isinstance(acl, dict) else ""
        can_write = False
        for token in str(rules).split():
            low = token.lower()
            if low in _WRITE_CATEGORIES:
                can_write = True
            elif low in ("-@all", "nocommands", "-@write"):
                can_write = False
            elif low.startswith("+") and low[1:].split("|")[0] in _WRITE_COMMANDS:
                can_write = True
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_commands",
                granted=can_write,
                detail=f"ACL command rules: {rules}",
                remediation="Restrict the user to '-@all +@read +@connection'."
                if can_write
                else None,
            ),
        ]
        return PermissionReport(account=whoami, can_write=can_write, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        profile = super().probe_capabilities()
        if self.check_permissions().can_write:
            profile = profile.with_override(
                cap(
                    "connection.read_only_session",
                    U,
                    "This account can run write commands; only the adapter guard prevents writes.",
                )
            )
        if not self.config.tls:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        if not self.config.cluster and self.server_info().details.get("mode") != "standalone":
            profile = profile.with_override(
                cap(
                    "connection.basic",
                    P,
                    "This server is part of a Redis Cluster: only its own keys are seen. "
                    "Turn on the Redis Cluster setting to read every master.",
                )
            )
        return profile

    canonicalization_rules = CANONICALIZATION

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_redis(self, builder, monitor, db=self.config.db)

    def _close(self) -> None:
        for node in getattr(self, "_masters", {}).values():
            node.close()
        client = getattr(self, "_client", None)
        if client is not None:
            client.close()
        self._files.cleanup()


class RedisAdapter(Adapter):
    info = AdapterInfo(
        id="redis",
        display_name="Redis",
        family=DatabaseFamily.KEY_VALUE,
        engine="redis",
        driver=DriverInfo(package="redis", license="MIT"),
        query_languages=["redis-commands"],
        description="Redis 6.2-7.4 (single server, Sentinel or Cluster) via redis-py.",
        documentation_url="https://redis.io/docs/latest/",
    )
    config_model = RedisConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> RedisSession:
        assert isinstance(config, RedisConfig)
        return RedisSession(self, config, mode, context)
