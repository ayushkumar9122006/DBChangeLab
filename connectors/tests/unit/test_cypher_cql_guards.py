from __future__ import annotations

import pytest
from neo4j.exceptions import ServiceUnavailable

from dbchangelab_connectors.graph.neo4j import _map_error, assert_read_only_cypher
from dbchangelab_connectors.sdk.errors import ConnectionFailed, ReadOnlyViolation, TlsError
from dbchangelab_connectors.wide_column.base import assert_select


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n:Person {name: 'CREATE'}) RETURN n // DELETE later",
        "MATCH (n) RETURN n.`set` /* MERGE */ LIMIT 5;",
        "MATCH (n) CALL (n) { MATCH (n)--(m) RETURN count(m) AS c } RETURN n, c",
        "CALL db.labels() YIELD label RETURN label",
        "SHOW INDEXES",
    ],
)
def test_cypher_reads(query: str) -> None:
    assert_read_only_cypher(query)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n) DETACH DELETE n",
        "match (n) set n.x = 1",
        "LOAD CSV FROM 'http://169.254.169.254/' AS row RETURN row",
        "CALL apoc.load.json('http://internal') YIELD value RETURN value",
        "CALL dbms.setConfigValue('a', 'b')",
        r"RETURN 1 \u0043REATE (n)",
        r"RETURN '\u0027 CREATE (n) //'",
        "RETURN 1; MATCH (n) DELETE n",
        "RETURN 'a /* ' CREATE (n) // */",
        "/* ' */ CREATE (n) //'",
        "RETURN 'unterminated",
        "USE system SHOW USERS",
    ],
)
def test_cypher_that_is_refused(query: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_cypher(query)


@pytest.mark.parametrize(
    "query", ["SELECT * FROM a.b WHERE c = ';'", "-- note\nselect a from b;", "/* x */ SELECT 1"]
)
def test_cql_reads(query: str) -> None:
    assert_select(query)


@pytest.mark.parametrize(
    "query",
    [
        "INSERT INTO a (b) VALUES (1)",
        "SELECT a FROM b; DROP TABLE c",
        "BEGIN BATCH DELETE FROM a WHERE b = 1 APPLY BATCH",
        "/* SELECT */ TRUNCATE a",
        "SELECTED",
    ],
)
def test_cql_that_is_refused(query: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_select(query)


def test_a_certificate_error_on_the_second_address_is_a_tls_error() -> None:
    # The driver's error when ::1 refuses the connection and 127.0.0.1 has a wrong certificate.
    exc = ServiceUnavailable(
        "Couldn't connect to localhost:7687 (resolved to ('[::1]:7687', '127.0.0.1:7687')):\n"
        "[Errno 111] Connection refused\n[SSLCertVerificationError] Connection Failed."
    )
    exc.__cause__ = ConnectionRefusedError(111, "Connection refused")
    assert isinstance(_map_error(exc), TlsError)
    assert isinstance(_map_error(ServiceUnavailable("Connection refused")), ConnectionFailed)
