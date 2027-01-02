"""SDK unit tests (no database needed)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import Field

from dbchangelab_connectors.document.mongodb import (
    MongoDBAdapter,
    assert_read_only_pipeline,
)
from dbchangelab_connectors.key_value.redis import RedisAdapter, assert_read_only_command
from dbchangelab_connectors.relational.mysql import MySQLAdapter
from dbchangelab_connectors.relational.postgresql import PostgresAdapter, PostgresConfig
from dbchangelab_connectors.relational.sqlite import SQLiteAdapter
from dbchangelab_connectors.sdk.adapter import Adapter, run_connection_test
from dbchangelab_connectors.sdk.capabilities import (
    CAPABILITY_CATALOG,
    CapabilityLevel,
    CapabilityProfile,
    P,
    S,
    U,
    cap,
)
from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField
from dbchangelab_connectors.sdk.errors import (
    ConfigurationError,
    PolicyViolation,
    ReadOnlyViolation,
)
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy, HostPolicy
from dbchangelab_connectors.sdk.redaction import REDACTED, redact_text
from dbchangelab_connectors.sdk.registry import AdapterRegistry, validate_adapter
from dbchangelab_connectors.sdk.sql_guard import assert_read_only_sql
from dbchangelab_connectors.sdk.types import parse_version

pytestmark = pytest.mark.unit
ADAPTERS: list[type[Adapter]] = [
    PostgresAdapter,
    MySQLAdapter,
    SQLiteAdapter,
    MongoDBAdapter,
    RedisAdapter,
]


@pytest.mark.parametrize("adapter_cls", ADAPTERS)
def test_adapters_validate_and_cover_catalog(adapter_cls: type[Adapter]) -> None:
    adapter = adapter_cls()
    validate_adapter(adapter.info.id, adapter)
    for key, definition in CAPABILITY_CATALOG.items():
        if not definition.implemented:
            status = adapter.declared_capabilities.capabilities[key]
            assert status.level is CapabilityLevel.UNSUPPORTED
            assert "Not implemented" in status.limitations[0]


def test_entry_points_discover_every_adapter() -> None:
    registry = AdapterRegistry.discover()
    ids = {r.id: r.status for r in registry.all()}
    assert ids == {
        k: "available"
        for k in (
            "cassandra",
            "clickhouse",
            "cockroachdb",
            "couchdb",
            "tidb",
            "trino",
            "arangodb",
            "influxdb",
            "firebird",
            "questdb",
            "prometheus",
            "victoriametrics",
            "pinot",
            "janusgraph",
            "h2",
            "aerospike",
            "solr",
            "presto",
            "druid",
            "memgraph",
            "timescaledb",
            "valkey",
            "yugabytedb",
            "duckdb",
            "elasticsearch",
            "mariadb",
            "mongodb",
            "mysql",
            "neo4j",
            "opensearch",
            "postgresql",
            "redis",
            "scylladb",
            "sqlite",
        )
    }


def test_registry_isolates_broken_adapters() -> None:
    class Broken(Adapter):
        def __init__(self) -> None:
            raise RuntimeError("boom")

    class Overclaims(PostgresAdapter):
        declared_capabilities = PostgresAdapter.declared_capabilities.model_copy(
            update={
                "capabilities": {
                    **PostgresAdapter.declared_capabilities.capabilities,
                    "connection.ssh_tunnel": cap("connection.ssh_tunnel", S),
                }
            }
        )

    registry = AdapterRegistry.from_adapters(
        {"broken": Broken, "postgresql": Overclaims, "mysql": MySQLAdapter}
    )
    assert registry.get("broken").status == "unavailable"  # type: ignore[union-attr]
    over = registry.get("postgresql")
    assert over is not None and over.status == "unavailable"
    assert "no implementation" in (over.reason or "")
    assert registry.available("mysql") is not None
    assert registry.available("broken") is None


def test_registry_rejects_id_mismatch() -> None:
    with pytest.raises(ValueError, match="does not match"):
        validate_adapter("other", PostgresAdapter())


@pytest.mark.parametrize(
    "adapter_cls", [PostgresAdapter, MySQLAdapter, MongoDBAdapter, RedisAdapter]
)
def test_secret_fields_are_write_only(adapter_cls: type[Adapter]) -> None:
    model = adapter_cls.config_model
    names = model.secret_field_names()
    assert "password" in names
    assert names <= {"password", "client_key", "ssh_private_key", "sentinel_password"}
    for name in names:
        prop = model.form_schema()["properties"][name]
        assert any(b.get("writeOnly") and b.get("x-secret") for b in [prop, *prop.get("anyOf", [])])


PEM = "-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----"


def _pg(**overrides: Any) -> dict[str, Any]:
    return {"host": "db.example.test", "database": "app", "username": "ro", **overrides}


@pytest.mark.parametrize(
    ("public", "secrets", "message"),
    [
        ({"client_certificate": PEM}, {}, "needed together"),
        ({}, {"client_key": "-----BEGIN PRIVATE KEY-----"}, "needed together"),
        ({"client_certificate": PEM}, {"client_key": "no key"}, "PEM form"),
        ({"ssh_host": "bastion"}, {}, "needs a username"),
        ({"ssh_host": "me@bastion"}, {}, "ssh_host"),
    ],
)
def test_incomplete_certificates_and_tunnels_are_refused(
    public: dict[str, Any], secrets: dict[str, str | None], message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        PostgresConfig.from_parts(_pg(**public), secrets)


def test_config_rejects_secrets_in_public_part() -> None:
    with pytest.raises(ConfigurationError, match="secret fields"):
        PostgresConfig.from_parts(_pg(password="x"), {})


def test_config_rejects_unknown_fields_and_secrets() -> None:
    with pytest.raises(ConfigurationError, match="Extra inputs"):
        PostgresConfig.from_parts(_pg(evil=1), {})
    with pytest.raises(ConfigurationError, match="unknown secret"):
        PostgresConfig.from_parts(_pg(), {"token": "x"})


def test_config_errors_do_not_echo_values() -> None:
    with pytest.raises(ConfigurationError) as info:
        PostgresConfig.from_parts(_pg(port="s3cr3t-value"), {})
    assert "s3cr3t-value" not in str(info.value)


def test_config_split_and_repr() -> None:
    cfg = PostgresConfig.from_parts(_pg(), {"password": "hunter2-hunter2"})
    public, secrets = cfg.split()
    assert "password" not in public and secrets == {"password": "hunter2-hunter2"}
    assert "hunter2" not in repr(cfg) and "hunter2" not in str(cfg)


@pytest.mark.parametrize("host", ["http://x", "user@host", "a/b", "a b"])
def test_host_field_rejects_urls(host: str) -> None:
    with pytest.raises(ConfigurationError):
        PostgresConfig.from_parts(_pg(host=host), {})


def test_pem_validation() -> None:
    with pytest.raises(ConfigurationError, match="PEM"):
        PostgresConfig.from_parts(_pg(ca_certificate="not a cert"), {})


def test_form_schema_has_ui_hints() -> None:
    schema = PostgresConfig.form_schema()
    assert schema["x-ui-groups"][0] == "Connection"
    assert schema["properties"]["host"]["x-ui-group"] == "Connection"


@pytest.mark.parametrize(
    "sql",
    [
        "select 1",
        "select * from t where a = %(a)s",
        "with x as (select 1) select * from x",
        "(select 1) union all (select 2)",
    ],
)
def test_sql_guard_allows_reads(sql: str) -> None:
    assert_read_only_sql(sql, "postgres")


@pytest.mark.parametrize(
    "sql",
    [
        "insert into t values (1)",
        "update t set a = 1",
        "delete from t",
        "drop table t",
        "create table t (a int)",
        "alter table t add b int",
        "truncate t",
        "with x as (delete from t returning *) select * from x",
        "select * into t2 from t",
        "select * from t for update",
        "select 1; drop table t",
        "set role admin",
        "copy t to stdout",
        "grant select on t to u",
        "vacuum",
        "call p()",
        "",
        "selec 1",
        "explain analyze delete from t",
        "begin",
        "commit",
    ],
)
def test_sql_guard_rejects_writes(sql: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_sql(sql, "postgres")


@pytest.mark.parametrize(
    "sql",
    [
        "select * from t into outfile '/tmp/x'",
        "replace into t values (1)",
        "load data infile 'x' into table t",
        "select * from t lock in share mode",
        "handler t open",
    ],
)
def test_sql_guard_rejects_mysql_writes(sql: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_sql(sql, "mysql")


@pytest.mark.parametrize(
    "pipeline",
    [
        [{"$out": "x"}],
        [{"$merge": {"into": "x"}}],
        [{"$lookup": {"from": "a", "pipeline": [{"$merge": "x"}], "as": "y"}}],
        [{"$facet": {"a": [{"$out": "x"}]}}],
        {"$where": "sleep(100)"},
        [{"$project": {"x": {"$function": {"body": "f", "args": [], "lang": "js"}}}}],
    ],
)
def test_mongo_guard_rejects(pipeline: Any) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_pipeline(pipeline)


def test_mongo_guard_allows_reads() -> None:
    assert_read_only_pipeline([{"$match": {"a": {"$gt": 1}}}, {"$group": {"_id": "$b"}}])


@pytest.mark.parametrize(
    "args", [("GET", "k"), ("scan", 0), ("MEMORY", "USAGE", "k"), ("ZRANGE", "z", 0, -1)]
)
def test_redis_guard_allows_reads(args: tuple[Any, ...]) -> None:
    assert_read_only_command(args)


@pytest.mark.parametrize(
    "args",
    [
        ("SET", "k", "v"),
        ("DEL", "k"),
        ("KEYS", "*"),
        ("CONFIG", "SET", "x", "y"),
        ("MEMORY", "PURGE"),
        ("SORT", "k", "STORE", "d"),
        ("EVAL", "x", 0),
        ("FLUSHALL",),
        ("GEOSEARCH", "k", "STOREDIST"),
        (),
        ("OBJECT",),
    ],
)
def test_redis_guard_rejects(args: tuple[Any, ...]) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_command(args)


@pytest.mark.parametrize("host", ["169.254.169.254", "fe80::1", "0.0.0.0"])  # noqa: S104
def test_host_policy_blocks_metadata_and_link_local(host: str) -> None:
    with pytest.raises(PolicyViolation):
        HostPolicy().check(host, 5432)


def test_host_policy_allows_public_and_loopback() -> None:
    HostPolicy().check("127.0.0.1", 5432)
    HostPolicy().check("192.0.2.10", 5432)


def test_host_policy_is_configurable() -> None:
    with pytest.raises(PolicyViolation):
        HostPolicy(blocked_networks=("10.0.0.0/8",)).check("10.1.2.3", 1)


def test_adapter_open_enforces_host_policy() -> None:
    adapter = PostgresAdapter()
    cfg = adapter.parse_config(_pg(host="169.254.169.254"), {"password": "x"})
    result = run_connection_test(adapter, cfg)
    assert not result.ok and result.error is not None
    assert result.error["category"] == "policy_violation"


def test_filesystem_policy(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (allowed / "a.db").touch()
    policy = FilesystemPolicy((str(allowed),))
    assert policy.resolve(str(allowed / "a.db")) == (allowed / "a.db").resolve()
    with pytest.raises(PolicyViolation):
        policy.resolve(str(allowed / ".." / "x.db"))
    os.symlink("/etc/passwd", allowed / "link.db")
    with pytest.raises(PolicyViolation):
        policy.resolve(str(allowed / "link.db"))
    with pytest.raises(PolicyViolation, match="disabled"):
        FilesystemPolicy().resolve(str(allowed / "a.db"))


def test_only_read_only_sessions_open() -> None:
    from dbchangelab_connectors.sdk.types import AccessMode

    adapter = SQLiteAdapter()
    cfg = adapter.parse_config({"path": "/tmp/x.db"}, {})
    with pytest.raises(ConfigurationError, match="read-only"):
        adapter.open(cfg, context=AdapterContext(), mode=AccessMode.READ_WRITE)


def test_redaction() -> None:
    text = "failed for postgresql://bob:s3cret@db/x password=hunter2 and s3cret again"
    out = redact_text(text, ["s3cret"])
    assert "s3cret" not in out and "hunter2" not in out and REDACTED in out
    assert redact_text("using password: YES") == "using password: YES"


def test_capability_override_never_raises_level() -> None:
    profile = CapabilityProfile.build(cap("connection.basic", P))
    raised = profile.with_override(cap("connection.basic", S))
    assert raised.level("connection.basic") is CapabilityLevel.PARTIAL
    lowered = profile.with_override(cap("connection.basic", U))
    assert lowered.level("connection.basic") is CapabilityLevel.UNSUPPORTED
    assert lowered.never_exceeds(profile)
    with pytest.raises(KeyError):
        cap("made.up", S)


def test_parse_version() -> None:
    assert parse_version("16.4 (Debian 16.4-1)") == (16, 4)
    assert parse_version("8.0.36-log") == (8, 0, 36)
    assert parse_version("7.2.4") == (7, 2, 4)


def test_custom_config_secret_detection() -> None:
    class C(ConnectionConfig):
        api_key: SecretField = Field(title="Key")
        other: str = "x"

    assert C.secret_field_names() == {"api_key"}
