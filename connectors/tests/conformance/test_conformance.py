"""Shared conformance suite, run against every real target."""

from __future__ import annotations

import socket
import time

import pytest

from dbchangelab_connectors.sdk.adapter import Adapter, Session, run_connection_test
from dbchangelab_connectors.sdk.capabilities import CAPABILITY_CATALOG, CapabilityLevel
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    AuthenticationFailed,
    ConnectionFailed,
    PermissionDenied,
    ReadOnlyViolation,
    TimeoutExceeded,
    TlsError,
)
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.registry import AdapterRegistry, validate_adapter
from tests.conformance.targets import SEEDED_ROWS, Target, ca

pytestmark = pytest.mark.conformance


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.proves("adapter.registration")
def test_adapter_is_registered_and_valid(target: Target, registry: AdapterRegistry) -> None:
    reg = registry.get(target.adapter_id)
    assert reg is not None and reg.status == "available", reg
    assert reg.adapter is not None
    validate_adapter(target.adapter_id, reg.adapter)
    assert set(reg.adapter.declared_capabilities.capabilities) == set(CAPABILITY_CATALOG)


@pytest.mark.proves("connection.basic", "server.version")
def test_connects_and_detects_version(target: Target, ro_session: Session) -> None:
    info = ro_session.server_info()
    assert info.version.startswith(target.version_prefix), info.version
    assert info.version_tuple and any(info.version_tuple)  # Presto is 0.x


@pytest.mark.proves("server.health")
def test_health(ro_session: Session) -> None:
    report = ro_session.health()
    assert report.ok and report.latency_ms >= 0


@pytest.mark.proves("connection.tls")
def test_tls_with_verified_certificate(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    if target.tls is None:
        pytest.skip("TLS is not applicable to this engine")
    if ca() is None:
        pytest.fail("test CA missing: run tests/containers/gen-certs.sh")
    public, secrets = target.ro
    with adapter.open(
        adapter.parse_config({**public, **target.tls}, secrets), context=context
    ) as session:
        info = session.server_info()
        assert info.details.get("ssl", info.details.get("tls")) is True
    wrong = {**public, **target.tls, "ca_certificate": ca("other-ca.pem")}
    with pytest.raises(TlsError):
        adapter.open(adapter.parse_config(wrong, secrets), context=context)


@pytest.mark.proves("connection.basic")
def test_wrong_password_is_normalised_and_redacted(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    public, secrets = target.ro
    if not secrets:
        pytest.skip("engine has no authentication")
    bad = "Wr0ng-p4ssw0rd-xyz"
    wrong = dict.fromkeys(secrets, bad)
    with pytest.raises(AuthenticationFailed) as info:
        adapter.open(adapter.parse_config(public, wrong), context=context)
    assert bad not in str(info.value)
    result = run_connection_test(adapter, adapter.parse_config(public, wrong), context)
    assert not result.ok and result.error is not None
    assert result.error["category"] == "authentication_failed"
    assert bad not in result.model_dump_json()


@pytest.mark.proves("connection.timeouts")
def test_unreachable_server_fails_fast(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    if target.port is None:
        pytest.skip("not a network engine")
    public, secrets = target.ro
    cfg = adapter.parse_config(
        {**public, "host": "127.0.0.1", "port": _free_port(), "connect_timeout_s": 2}, secrets
    )
    start = time.monotonic()
    with pytest.raises(ConnectionFailed):
        adapter.open(cfg, context=context)
    assert time.monotonic() - start < 8


@pytest.mark.proves("connection.timeouts")
def test_operation_timeout(target: Target, ro_session: Session) -> None:
    assert target.slow_operation is not None
    start = time.monotonic()
    with pytest.raises(TimeoutExceeded):
        target.slow_operation(ro_session)
    assert time.monotonic() - start < 10


@pytest.mark.proves("query.read")
def test_reads_seeded_data(target: Target, ro_session: Session) -> None:
    assert target.count_seeded(ro_session) == SEEDED_ROWS


@pytest.mark.proves("connection.read_only_guard")
def test_guard_rejects_writes(target: Target, ro_session: Session, admin_session: Session) -> None:
    with pytest.raises(ReadOnlyViolation):
        target.guarded_write(ro_session)
    with pytest.raises(ReadOnlyViolation):
        target.guarded_write(admin_session)
    assert target.count_seeded(admin_session) == SEEDED_ROWS


@pytest.mark.proves("connection.read_only_session")
def test_server_rejects_writes_that_bypass_the_guard(
    target: Target, ro_session: Session, admin_session: Session
) -> None:
    if target.ro_can_write and not target.server_read_only_for_admin:
        pytest.skip("neither a read-only session nor accounts that cannot write")
    if target.server_read_only_for_admin:
        # Even a fully privileged account cannot write through a DBChangeLab session.
        with pytest.raises(ReadOnlyViolation):
            target.raw_write(admin_session)
    else:
        # No read-only session mode: the engine refuses only because of account rights.
        with pytest.raises(PermissionDenied):
            target.raw_write(ro_session)
    assert target.count_seeded(admin_session) == SEEDED_ROWS


@pytest.mark.proves("permissions.probe")
def test_permission_probe(target: Target, ro_session: Session, admin_session: Session) -> None:
    ro = ro_session.check_permissions()
    assert ro.can_write == target.ro_can_write, ro
    assert any(c.name in {"connect", "file_readable"} for c in ro.checks)
    assert admin_session.check_permissions().can_write is target.admin_can_write


@pytest.mark.proves("capabilities.effective")
def test_effective_capabilities_never_exceed_declared(
    adapter: Adapter, ro_session: Session, admin_session: Session
) -> None:
    for session in (ro_session, admin_session):
        effective = session.probe_capabilities()
        assert effective.never_exceeds(adapter.declared_capabilities)
        for key, definition in CAPABILITY_CATALOG.items():
            if not definition.implemented:
                assert effective.level(key) is CapabilityLevel.UNSUPPORTED


@pytest.mark.proves("connection.basic")
def test_connection_test_result_has_no_secrets(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    cfg = adapter.parse_config(*target.ro)
    result = run_connection_test(adapter, cfg, context)
    assert result.ok, result.error
    dumped = result.model_dump_json()
    for secret in cfg.secret_values():
        assert secret not in dumped
        assert secret not in repr(cfg)


def test_closed_session_is_idempotent(ro_session: Session) -> None:
    ro_session.close()
    ro_session.close()
    assert ro_session.closed


def test_errors_are_adapter_errors_only(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    """No raw driver exception escapes ``open`` for a bad host."""
    public, secrets = target.ro
    if target.port is None:
        cfg = adapter.parse_config({**public, "path": "/nonexistent/x.db"}, secrets)
    else:
        cfg = adapter.parse_config({**public, "host": "does-not-exist.invalid"}, secrets)
    with pytest.raises(AdapterError):
        adapter.open(cfg, context=context)


@pytest.mark.proves("server.version")
def test_scylladb_role_that_may_not_read_the_version(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    if target.adapter_id != "scylladb":
        pytest.skip("ScyllaDB protects its version table")
    from tests.conformance.targets import RO_PASSWORD, cql_admin

    assert target.port is not None
    with cql_admin(target.port) as cluster:
        cluster.connect().execute(
            f"CREATE ROLE IF NOT EXISTS dbcl_bare WITH PASSWORD = '{RO_PASSWORD}' AND LOGIN = true"
        )
    config = adapter.parse_config({**target.ro[0], "username": "dbcl_bare"}, target.ro[1])
    with adapter.open(config, context=context) as session:
        assert session.server_info().version == "unknown"


@pytest.mark.proves("connection.read_only_session")
def test_neo4j_read_mode_covers_schema_and_users(target: Target, admin_session: Session) -> None:
    if target.adapter_id != "neo4j":
        pytest.skip("Neo4j access modes")
    run = admin_session._run  # type: ignore[attr-defined]
    for statement in (
        "CREATE INDEX sneaky FOR (n:X) ON (n.y)",
        "CREATE USER sneaky SET PASSWORD 'sneaky-password'",
        "CALL db.createLabel('Sneaky')",
    ):
        with pytest.raises(AdapterError):
            run(statement)
    assert not run("SHOW USERS YIELD user WHERE user = 'sneaky' RETURN user")[1]


@pytest.mark.proves("connection.read_only_session")
def test_clickhouse_account_with_a_read_only_profile(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    """Such an account may not send any setting, including readonly itself."""
    if target.adapter_id != "clickhouse":
        pytest.skip("ClickHouse settings profiles")
    public, secrets = target.ro
    config = adapter.parse_config({**public, "username": "dbcl_profile"}, secrets)
    with adapter.open(config, context=context) as session:
        assert target.count_seeded(session) == SEEDED_ROWS
        assert session.check_permissions().can_write is False
        assert session.probe_capabilities().level("connection.timeouts") is CapabilityLevel.PARTIAL


@pytest.mark.proves("connection.read_only_guard")
def test_trino_refuses_table_functions_and_other_writes(
    target: Target, admin_session: Session
) -> None:
    if target.adapter_id not in {"trino", "presto"}:
        pytest.skip("Trino table functions")
    query = admin_session.query  # type: ignore[attr-defined]
    with pytest.raises(ReadOnlyViolation):
        query("select * from table(system.query(query => 'drop table x'))")
    for statement in (
        "create table sneaky as select 1 a",
        "create view sneaky as select 1 a",
        "drop table customers",
        "create schema memory.sneaky",
    ):
        with pytest.raises(ReadOnlyViolation):
            admin_session._run_read(statement, None, 1)  # type: ignore[attr-defined]
    # The aborted transactions leave the session usable.
    assert query("select count(*) from customers").rows == [[SEEDED_ROWS]]
    assert query("select * from customers", max_rows=3).truncated


@pytest.mark.proves("connection.read_only_guard")
def test_firebird_sequences_do_not_advance(target: Target, admin_session: Session) -> None:
    if target.adapter_id != "firebird":
        pytest.skip("Firebird sequences ignore read-only transactions")
    from tests.conformance.targets import firebird_admin

    conn = firebird_admin(target.port)
    conn.cursor().execute("recreate sequence guard_probe")
    conn.commit()

    def current() -> int:
        cursor = conn.cursor()
        cursor.execute("select gen_id(guard_probe, 0) from rdb$database")
        return int(cursor.fetchone()[0])

    before = current()
    for sql in (
        "select gen_id(guard_probe, 1) from rdb$database",
        "select GEN_ID /* x */ (guard_probe, 1) from rdb$database",
        "select next value for guard_probe from rdb$database",
        "select next /* x */ value for guard_probe from rdb$database",
        "execute block as begin in autonomous transaction do delete from customers; end",
    ):
        with pytest.raises(ReadOnlyViolation):
            admin_session.query(sql)  # type: ignore[attr-defined]
    assert current() == before
    conn.close()
    assert admin_session.server_info().details["wire_encryption"]


@pytest.mark.proves("connection.read_only_guard")
def test_arangodb_refuses_indirect_writes(target: Target, admin_session: Session) -> None:
    if target.adapter_id != "arangodb":
        pytest.skip("AQL")
    for query in (
        "LET x = (FOR c IN customers UPDATE c WITH {a: 1} IN customers RETURN 1) RETURN x",
        "UPSERT {a: 1} INSERT {a: 1} UPDATE {a: 2} IN customers",
        "RETURN SHOP::TAX(1)",
        "RETURN CALL('SHOP::TAX', 1)",
        "RETURN APPLY(CONCAT('SHOP::', 'TAX'), [1])",
    ):
        with pytest.raises(ReadOnlyViolation):
            admin_session.aql(query)  # type: ignore[attr-defined]


@pytest.mark.proves("connection.read_only_guard")
def test_influxdb_refuses_indirect_writes(target: Target, admin_session: Session) -> None:
    if target.adapter_id != "influxdb":
        pytest.skip("Flux")
    source = 'from(bucket: "conformance") |> range(start: -30d)'
    for query in (
        f'write = to\n{source} |> write(bucket: "conformance")',
        f'import "influxdata/influxdb"\n{source} |> influxdb.wideTo(bucket: "conformance")',
        f'import "http"\n{source} |> http.to(url: "http://127.0.0.1")',
        f'import x "sql"\n{source}',
        'from(bucket: "conformance", host: "http://127.0.0.1:1", token: "x") |> range(start: -1h)',
        'from(bucket: "conformance", "host": "http://127.0.0.1:1") |> range(start: -1h)',
        f'option task = {{name: "x", every: 1h}}\n{source}',
    ):
        with pytest.raises(ReadOnlyViolation):
            admin_session.flux(query)  # type: ignore[attr-defined]


@pytest.mark.proves("connection.read_only_guard", "query.read")
def test_questdb_refuses_server_functions(target: Target, admin_session: Session) -> None:
    if target.adapter_id != "questdb":
        pytest.skip("QuestDB functions")
    query = admin_session.query  # type: ignore[attr-defined]
    for sql in (
        "select simulate_crash('0')",
        "select \"simulate_crash\" /* x */ ('0')",
        "select * from READ_PARQUET('x.parquet')",
        "select reload_config()",
        "vacuum table customers",  # QuestDB allows this one to its read-only user
    ):
        with pytest.raises(ReadOnlyViolation):
            query(sql)
    # A long answer is cut off and leaves the session usable.
    cut = query("select x from long_sequence(100000000)", max_rows=3)
    assert cut.truncated and cut.rows == [[1], [2], [3]] and cut.columns == ["x"]
    assert query("select count(*) from customers").rows == [[SEEDED_ROWS]]
    assert query("select id from customers where id = %s", (7,)).rows == [[7]]


@pytest.mark.proves("connection.read_only_guard")
def test_solr_passes_on_only_known_parameters(target: Target, admin_session: Session) -> None:
    if target.adapter_id != "solr":
        pytest.skip("Solr parameters")
    search = admin_session.search  # type: ignore[attr-defined]
    for name in ("qt", "stream.body", "stream.url", "shards", "json", "expr", "commit", "wt"):
        with pytest.raises(ReadOnlyViolation):
            search("conformance", {"q": "*:*", name: "x"})
    with pytest.raises(AdapterError):
        search("conformance/update", {"q": "*:*"})
    some = search("conformance", {"q": "*:*", "fl": ["id"], "sort": "id asc"}, rows=2)
    assert some.columns == ["id"] and some.rows == [["1"], ["10"]] and some.truncated


@pytest.mark.proves("query.read")
def test_prometheus_answers(target: Target, ro_session: Session) -> None:
    if target.adapter_id not in {"prometheus", "victoriametrics"}:
        pytest.skip("PromQL")
    promql = ro_session.promql  # type: ignore[attr-defined]
    assert promql("count(customers)").rows == [[str(SEEDED_ROWS)]]
    assert promql("scalar(vector(3))").rows == [["3"]]
    assert promql("customers", max_rows=2).truncated
    for wrong in ("customers[5m]", "sum("):
        with pytest.raises(AdapterError):
            promql(wrong)
