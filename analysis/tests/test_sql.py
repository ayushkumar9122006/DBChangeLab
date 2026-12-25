from dbchangelab_analysis import sql
from dbchangelab_analysis.detectors.files import migration_tool_for_sql, split_statements
from dbchangelab_analysis.model import Operation
from dbchangelab_analysis.parsing import DYNAMIC


def tables(query: str, engine: str | None = "postgresql") -> dict[str, tuple[str, list[str]]]:
    result = sql.analyze(query, engine)
    assert result.parsed, result.error
    return {t.name: (t.operation.value, t.fields) for t in result.tables}


def test_join_attributes_columns_by_alias() -> None:
    got = tables(
        "SELECT c.email, o.total FROM customers c JOIN orders o ON o.customer_id = c.id "
        "WHERE o.status = %s"
    )
    assert got["customers"] == ("read", ["email", "id"])
    assert got["orders"][0] == "read"
    assert set(got["orders"][1]) == {"total", "customer_id", "status"}


def test_write_operations_and_targets() -> None:
    assert tables("INSERT INTO orders (customer_id, total) VALUES ($1, $2)")["orders"] == (
        "write",
        ["customer_id", "total"],
    )
    got = tables("UPDATE orders SET status = :s WHERE id IN (SELECT order_id FROM refunds)")
    assert got["orders"][0] == "write"
    assert got["refunds"][0] == "read"
    assert tables("DELETE FROM sessions WHERE expires_at < now()")["sessions"][0] == "delete"
    assert tables("TRUNCATE audit_log")["audit_log"][0] == "delete"


def test_cte_names_are_not_tables() -> None:
    got = tables(
        "WITH recent AS (SELECT * FROM orders WHERE created_at > ?) "
        "INSERT INTO order_archive SELECT * FROM recent"
    )
    assert set(got) == {"orders", "order_archive"}
    assert got["order_archive"][0] == "write"


def test_ddl() -> None:
    assert tables("CREATE TABLE t (id int)")["t"][0] == "ddl"
    assert tables("ALTER TABLE customers ADD COLUMN phone text")["customers"][0] == "ddl"
    assert tables("DROP TABLE IF EXISTS legacy")["legacy"][0] == "ddl"
    assert tables("CREATE INDEX ix ON orders (status)")["orders"] == ("ddl", ["status"])


def test_statements_sqlglot_keeps_as_commands() -> None:
    assert tables("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY") == {
        "audit_events": ("ddl", [])
    }
    assert tables("CREATE POLICY p ON projects USING (true)") == {"projects": ("ddl", [])}
    assert tables("GRANT SELECT, INSERT ON audit_events TO app") == {"audit_events": ("ddl", [])}
    assert tables("GRANT USAGE ON SCHEMA public TO app") == {}


def test_schema_qualified_names_and_dialects() -> None:
    assert "sales.orders" in tables("SELECT * FROM sales.orders")
    assert "orders" in tables("SELECT TOP 5 * FROM orders WHERE id = @id", "mssql")
    assert "orders" in tables("SELECT * FROM `orders` WHERE id = ?", "mysql")


def test_dynamic_table_is_flagged_not_named() -> None:
    result = sql.analyze(f"SELECT * FROM {DYNAMIC} WHERE id = 1", "postgresql")
    assert result.parsed and result.dynamic_table
    assert result.tables == []


def test_unparseable_sql_is_reported() -> None:
    result = sql.analyze("SELECT FROM WHERE (((", "postgresql")
    assert not result.parsed
    assert result.error


def test_looks_like_sql() -> None:
    assert sql.looks_like_sql("SELECT 1")
    assert sql.looks_like_sql("  -- comment\n  update x set a = 1")
    assert not sql.looks_like_sql("select a colour for the theme")
    assert not sql.looks_like_sql("Delete this item?")


def test_redaction_and_clipping() -> None:
    redacted = sql.redact("CREATE USER app WITH PASSWORD 'hunter2'")  # gitleaks:allow
    assert "hunter2" not in redacted
    assert "hunter2" not in sql.redact("dblink('postgresql://u:hunter2@db/x', 'select 1')")
    long = "SELECT " + ", ".join(f"c{i}" for i in range(2000)) + " FROM t"
    assert len(sql.clip(long)) <= sql.MAX_QUERY_TEXT + 2
    assert sql.digest("select  1") == sql.digest("select 1")


def test_split_statements_respects_quotes_comments_and_dollar_quotes() -> None:
    source = (
        b"-- header; not a statement\n"
        b"INSERT INTO t VALUES ('a;b', \"x;y\");\n"
        b"/* block; comment */ SELECT 1;\n"
        b"CREATE FUNCTION f() RETURNS int AS $body$ SELECT 1; $body$ LANGUAGE sql;\n"
        b"SELECT 'it''s; fine'"
    )
    parts = [source[s:e].decode() for s, e in split_statements(source)]
    assert parts[0] == "INSERT INTO t VALUES ('a;b', \"x;y\")"
    assert parts[1].endswith("SELECT 1")
    assert parts[2].startswith("CREATE FUNCTION") and parts[2].endswith("LANGUAGE sql")
    assert parts[3] == "SELECT 'it''s; fine'"
    assert len(parts) == 4


def test_migration_naming_conventions() -> None:
    assert migration_tool_for_sql("db/migration/V2_1__add_orders.sql") == ("flyway", "2_1")
    assert migration_tool_for_sql("prisma/migrations/20240101_init/migration.sql") == (
        "prisma",
        "20240101",
    )
    assert migration_tool_for_sql("migrations/000012_users.up.sql") == ("golang-migrate", "000012")
    assert migration_tool_for_sql("db/migrations/7_seed.sql") == ("sql", "7")
    assert migration_tool_for_sql("queries/report.sql") is None
    assert Operation.DDL.value == "ddl"


def test_backticks_and_dynamic_assignments_without_a_known_engine() -> None:
    result = sql.analyze(f"UPDATE `orders` SET {DYNAMIC} WHERE `id` = ?")
    assert result.parsed and [(t.name, t.operation.value) for t in result.tables] == [
        ("orders", "write")
    ]
    assert [
        t.name for t in sql.analyze(f"INSERT INTO `a` ({DYNAMIC}) VALUES ({DYNAMIC})").tables
    ] == ["a"]
