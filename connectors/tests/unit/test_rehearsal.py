"""Failure rehearsal on real SQLite files."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import pytest

from dbchangelab_connectors.relational.sqlite import SQLiteAdapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.experiment import ExperimentCancelled, ExperimentRefused
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy
from dbchangelab_connectors.sdk.rehearsal import RehearsalContract, RehearsalResult, RehearsalSpec

CHANGE = "UPDATE t SET a = a + 1; ALTER TABLE t ADD COLUMN c int"
CONTRACT = RehearsalContract(
    name="c is filled", severity="error", table="t", rule={"type": "not_null", "columns": ["b"]}
)


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "source.db"
    with sqlite3.connect(path) as db:
        db.executescript("CREATE TABLE t (a int, b text); INSERT INTO t VALUES (1, 'x'), (2, 'y');")
    return path


def _rehearse(path: Path, **fields: Any) -> RehearsalResult:
    adapter = SQLiteAdapter()
    config: ConnectionConfig = adapter.config_model.model_validate({"path": str(path)})
    context = AdapterContext(filesystem_policy=FilesystemPolicy([str(path.parent)]))
    contracts = fields.pop("contracts", [CONTRACT])
    monitor = fields.pop("monitor", lambda stage, progress: None)
    spec = RehearsalSpec.model_validate({"change": CHANGE, "failure": "interruption", **fields})
    result, _ = adapter.run_rehearsal(
        config, context, spec, contracts, monitor,
        sandbox_name="unused", leftovers=[], max_bytes=2**30,
    )  # fmt: skip
    return result


def _copies() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("dbcl-experiment-*")}


def test_transaction_rolls_back_and_rerun_recovers(database: Path) -> None:
    before, copies = database.read_bytes(), _copies()
    result = _rehearse(database)
    assert [p.name for p in result.phases] == ["uninterrupted", "failure", "recovery"]
    assert result.phases[1].state == "unchanged" and result.outcome == "recovered"
    assert result.cleaned and _copies() == copies and database.read_bytes() == before


def test_an_added_empty_column_is_not_a_data_difference(database: Path) -> None:
    result = _rehearse(
        database, change="ALTER TABLE t ADD COLUMN c int; CREATE INDEX t_c ON t (c)",
        transactional=False, recovery="none",
    )  # fmt: skip
    assert not any("values" in d for d in result.phases[1].differences), result


def test_without_a_transaction_a_rerun_fails(database: Path) -> None:
    result = _rehearse(database, transactional=False, after_statement=2)
    assert result.phases[1].state == "fully_applied"
    assert result.outcome == "recovery_failed"  # the column already exists
    partial = _rehearse(database, transactional=False, recovery="none")
    assert partial.outcome == "left_partial"
    assert "table t: same number of rows, different values" in partial.phases[1].differences[0]


def test_rerun_that_repeats_an_update_is_not_recovery(database: Path) -> None:
    result = _rehearse(
        database, change="UPDATE t SET a = a + 1; UPDATE t SET b = NULL WHERE a = 0",
        transactional=False,
    )  # fmt: skip
    assert result.outcome == "not_recovered"
    assert any("different values" in d for d in result.phases[-1].differences)


def test_recovery_statements_restore_the_start(database: Path) -> None:
    result = _rehearse(
        database, transactional=False, recovery="sql", recovery_sql="UPDATE t SET a = a - 1"
    )
    assert result.outcome == "restored" and result.phases[-1].state == "unchanged"


def test_lock_timeout_and_broken_contracts(database: Path) -> None:
    locked = _rehearse(database, failure="lock_timeout")
    assert locked.outcome == "recovered"
    assert "locked" in (locked.phases[1].steps[0].error or "")
    broken = _rehearse(
        database, change="UPDATE t SET a = 0; UPDATE t SET b = NULL",
        transactional=False, after_statement=2, recovery="none",
    )  # fmt: skip
    assert broken.broken_contracts == ["c is filled"]


def test_change_that_fails_and_refusals(database: Path) -> None:
    assert _rehearse(database, change="ALTER TABLE t DROP COLUMN zz").outcome == "migration_fails"
    for fields in (
        {"change": "ATTACH DATABASE 'x' AS y"},
        {"after_statement": 3},
        {"recovery": "sql"},
    ):
        with pytest.raises(ExperimentRefused):
            _rehearse(database, **fields)


def test_cancel_removes_the_copies(database: Path) -> None:
    copies = _copies()

    def cancel(stage: str, progress: float) -> None:
        if stage == "Injecting the failure":
            raise ExperimentCancelled("Cancelled.")

    with pytest.raises(ExperimentCancelled):
        _rehearse(database, monitor=cancel)
    assert _copies() == copies
