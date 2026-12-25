from pathlib import Path

import duckdb
import pytest

from dbchangelab_connectors.relational.duckdb import DuckDBAdapter
from dbchangelab_connectors.sdk.errors import AdapterError, ReadOnlyViolation
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy


def _database(path: Path) -> Path:
    with duckdb.connect(str(path)) as conn:
        conn.execute("create table t (id integer)")
    return path


def _open(path: Path, allowed: Path):
    adapter = DuckDBAdapter()
    context = AdapterContext(filesystem_policy=FilesystemPolicy((str(allowed),)))
    return adapter.open(adapter.parse_config({"path": str(path)}, {}), context=context)


def test_files_outside_the_allowed_directories_are_refused(tmp_path: Path) -> None:
    (tmp_path / "allowed").mkdir()
    outside = _database(tmp_path / "outside.duckdb")
    with pytest.raises(AdapterError), _open(outside, tmp_path / "allowed"):
        pass


@pytest.mark.parametrize(
    "sql",
    [
        "select * from read_text('/etc/hostname')",
        "copy (select 1) to 'out.csv'",
        "attach 'other.duckdb'",
        "set enable_external_access = true",
    ],
)
def test_engine_refuses_file_access_without_the_statement_guard(tmp_path: Path, sql: str) -> None:
    path = _database(tmp_path / "a.duckdb")
    with _open(path, tmp_path) as session:
        with pytest.raises(AdapterError) as error:
            session._run_read(sql, None, 1)  # type: ignore[attr-defined]
        assert isinstance(error.value, ReadOnlyViolation) or "locked" in str(error.value)
