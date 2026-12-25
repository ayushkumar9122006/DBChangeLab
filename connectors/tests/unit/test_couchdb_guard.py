"""What the CouchDB adapter refuses to send. No server is needed: nothing leaves."""

from __future__ import annotations

from typing import Any

import pytest

from dbchangelab_connectors.document.couchdb import CouchDBSession
from dbchangelab_connectors.sdk.errors import ReadOnlyViolation


@pytest.fixture
def session() -> Any:
    class Recorder(CouchDBSession):
        def __init__(self) -> None:
            self._db = "/shop"
            self.sent: list[tuple[str, str]] = []

        def _send(self, method: str, path: str, body: Any = None) -> Any:
            self.sent.append((method, path))
            return {"docs": []}

    return Recorder()


@pytest.mark.parametrize(
    "path",
    ["_changes", "_security", "../_users/_all_docs", "a//b", "", "_design/x/_update/pay",
     "_design/x/_rewrite/y", "_design/x/_show/y", "_local/x"],
)  # fmt: skip
def test_refused_paths(session: Any, path: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        session.get(path)
    assert session.sent == []


def test_allowed_reads_are_get_and_quoted(session: Any) -> None:
    session.get("order:1?rev=x")
    session.get("_design/x/_view/by status")
    session.find({"type": "order"})
    assert session.sent == [
        ("GET", "/shop/order%3A1%3Frev%3Dx"),
        ("GET", "/shop/_design/x/_view/by%20status"),
        ("POST", "/shop/_find"),
    ]


@pytest.mark.parametrize("path", ["/_bulk_docs", "/_purge", "/_compact", "", "/_find/../_purge"])
def test_a_body_only_goes_to_find_and_explain(session: Any, path: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        session._read(path, body={})
    assert session.sent == []
