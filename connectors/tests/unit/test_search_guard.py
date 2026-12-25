import pytest

from dbchangelab_connectors.sdk.errors import QueryError, ReadOnlyViolation
from dbchangelab_connectors.search.base import _index_path, assert_read_only_body


@pytest.mark.parametrize(
    "body",
    [
        {"query": {"script": {"script": "x"}}},
        {"aggs": {"a": {"scripted_metric": {}}}},
        {"runtime_mappings": {}},
        {"query": {"bool": {"must": [{"script_score": {}}]}}},
    ],
)
def test_server_side_scripts_are_refused(body: dict) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_body(body)


@pytest.mark.parametrize("name", ["_bulk", "a/_doc", "a/../_security", "..", "A", "a b", "a?b=1"])
def test_index_names_cannot_change_the_request_path(name: str) -> None:
    with pytest.raises(QueryError):
        _index_path(name)


def test_ordinary_names_and_patterns_pass() -> None:
    assert _index_path("logs-2026.01*") == "logs-2026.01*"
    assert_read_only_body({"query": {"match_all": {}}})
