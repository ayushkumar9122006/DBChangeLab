"""Guards and parsers of the Trino, ArangoDB, InfluxDB and Firebird adapters, without a server."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from dbchangelab_connectors.analytical.trino import refuse_table_functions
from dbchangelab_connectors.analytical.trino_discovery import _PROPERTIES
from dbchangelab_connectors.document.arangodb import assert_read_only_ast
from dbchangelab_connectors.relational.firebird import _COMMENTS, _SEQUENCE, FirebirdConfig
from dbchangelab_connectors.relational.firebird_discovery import trigger_event, type_name
from dbchangelab_connectors.sdk.errors import ReadOnlyViolation
from dbchangelab_connectors.time_series.influxdb import assert_read_only_flux, parse_tables
from dbchangelab_connectors.time_series.influxdb_discovery import flux_string


@pytest.mark.parametrize(
    "sql",
    [
        "select * from table(system.query(query => 'x'))",
        "select * from table(pg.system.query(query => 'x')) t",
        "with a as (select * from table(pg.system.execute(query => 'x'))) select * from a",
        "select ((",
    ],
)
def test_trino_table_functions_are_refused(sql: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        refuse_table_functions(sql)


def test_trino_ordinary_reads_pass() -> None:
    refuse_table_functions("select a.x, n from t a cross join unnest(a.tags) u(n)")


def test_trino_table_properties() -> None:
    ddl = (
        "CREATE TABLE a.b.c (\n   id bigint\n)\nWITH (\n   format = 'ORC',\n   bucket_count = 4\n)"
    )
    found = _PROPERTIES.search(ddl)
    assert found and found[1].splitlines() == ["   format = 'ORC',", "   bucket_count = 4"]


@pytest.mark.parametrize(
    "node",
    [
        {"type": "insert"},
        {"type": "upsert"},
        {"type": "user function call", "name": "A::B"},
        {"type": "function call", "name": "call"},
        {"type": "function call", "name": "APPLY"},
    ],
)
def test_aql_writes_are_refused_at_any_depth(node: dict[str, Any]) -> None:
    tree = [{"type": "root", "subNodes": [{"type": "return", "subNodes": [node]}]}]
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_ast(tree)


def test_aql_reads_pass() -> None:
    assert_read_only_ast([{"type": "root", "subNodes": [{"type": "function call", "name": "SUM"}]}])


@pytest.mark.parametrize(
    "node",
    [
        {"type": "Identifier", "name": "to"},
        {"type": "OptionStatement"},
        {"type": "ImportDeclaration", "path": {"value": "http"}},
        {"type": "Property", "key": {"type": "Identifier", "name": "host"}},
        {"type": "Property", "key": {"type": "StringLiteral", "value": "host"}},
    ],
)
def test_flux_writes_and_remote_reads_are_refused(node: dict[str, Any]) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_flux({"type": "Package", "files": [{"body": [{"init": node}]}]})


def test_flux_strings_cannot_be_left() -> None:
    assert flux_string('a"b\\c${d}\n') == '"a\\"b\\\\c\\${d}\\n"'


def test_influx_tables_with_different_columns() -> None:
    text = (
        "#datatype,string,long,double\r\n,result,table,_value\r\n,_result,0,1.5\r\n\r\n"
        '#datatype,string,long,string,string\r\n,result,table,_value,h\r\n,_result,1,"a,b",x\r\n'
    )
    rows = parse_tables(text)
    assert rows[0]["_value"] == ("double", "1.5")
    assert rows[1]["_value"] == ("string", "a,b") and rows[1]["h"] == ("string", "x")


@pytest.mark.parametrize("sql", ["select gen_id(a,1)", "select NEXT/**/VALUE for a", "next\nvalue"])
def test_firebird_sequence_calls_are_recognised(sql: str) -> None:
    assert _SEQUENCE.search(_COMMENTS.sub(" ", sql))


@pytest.mark.parametrize(
    "database", ["other:/data/x.fdb", "inet://other/x", "//other/x", "\\\\o\\x"]
)
def test_firebird_database_cannot_name_another_host(database: str) -> None:
    with pytest.raises(ValidationError):
        FirebirdConfig(host="db", database=database, username="u", password="p")  # type: ignore[arg-type]


@pytest.mark.parametrize("database", ["employee", "/data/x.fdb", "C:\\data\\x.fdb"])
def test_firebird_local_databases(database: str) -> None:
    FirebirdConfig(host="db", database=database, username="u", password="p")  # type: ignore[arg-type]


def test_firebird_types_and_triggers() -> None:
    row = {
        "ftype": 16,
        "subtype": 1,
        "fscale": -2,
        "fprecision": 18,
        "chars": None,
        "charset": None,
    }
    assert type_name(row) == "NUMERIC(18,2)"
    assert type_name({**row, "subtype": 0, "fscale": 0}) == "BIGINT"
    assert type_name({**row, "ftype": 37, "chars": 5, "charset": "UTF8"}) == (
        "VARCHAR(5) CHARACTER SET UTF8"
    )
    assert trigger_event(1) == {"timing": "BEFORE", "events": ["INSERT"]}
    assert trigger_event(114) == {"timing": "AFTER", "events": ["INSERT", "UPDATE", "DELETE"]}
    assert trigger_event(17) == {"timing": "BEFORE", "events": ["INSERT", "UPDATE"]}
