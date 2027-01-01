"""Read-only checks of Memgraph and Druid that need no server."""

import pytest

from dbchangelab_connectors.analytical.druid import DruidSession
from dbchangelab_connectors.analytical.presto import PrestoSession
from dbchangelab_connectors.graph.memgraph import assert_read_only_memgraph
from dbchangelab_connectors.sdk.errors import (
    ConfigurationError,
    ReadOnlyViolation,
    TimeoutExceeded,
    UnsupportedOperation,
)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n) RETURN n",
        "  // a comment\n optional match (n) return n",
        "/* x */ UNWIND [1] AS x RETURN x",
        "RETURN 'CALL mg.load()' AS text",
        "MATCH (n) CALL { MATCH (m) RETURN count(m) AS c } RETURN c",
    ],
)
def test_memgraph_allows_plain_reads(query: str) -> None:
    assert_read_only_memgraph(query)


@pytest.mark.parametrize(
    "query",
    [
        "CREATE (:A)",
        "MATCH (n) DETACH DELETE n",
        "MATCH (n) SET n.a = 1",
        "SHOW USERS",
        "FREE MEMORY",
        "DUMP DATABASE",
        "STORAGE MODE IN_MEMORY_ANALYTICAL",
        "LOCK DATA DIRECTORY",
        "CALL mg.load_all()",
        "MATCH (n) CALL `mg`.load_all() RETURN n",
        "MATCH (n) CALL schema.assert({}, {}) YIELD * RETURN *",
        "RETURN 1; FREE MEMORY",
    ],
)
def test_memgraph_refuses_everything_else(query: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_memgraph(query)


def test_druid_errors_and_contracts() -> None:
    session = object.__new__(DruidSession)
    refused = session._status_error(
        400, {"errorMessage": "INSERT operations are not supported by requested SQL engine"}
    )
    assert isinstance(refused, ReadOnlyViolation)
    slow = session._status_error(504, {"category": "TIMEOUT", "errorMessage": "Query timed out"})
    assert isinstance(slow, TimeoutExceeded)
    with pytest.raises(UnsupportedOperation):
        session.check_contract("t", None)
    for sql in ("select * from table(extern('a','b'))", "delete from t"):
        with pytest.raises(ReadOnlyViolation):
            session.query(sql)


def test_presto_explains_a_refused_host_name() -> None:
    session = object.__new__(PrestoSession)
    session._encrypted = True
    refused = session._status_error(400, None)
    assert isinstance(refused, ConfigurationError) and "certificate" in refused.message
