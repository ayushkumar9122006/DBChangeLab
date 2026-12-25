"""SQLite keeps no query statistics; only tables and index definitions can be read."""

from __future__ import annotations

from typing import Any

from ..sdk.workload import IndexStat, TableStat, WorkloadData

_TABLES = (
    "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
)
_INDEXES = (
    'SELECT m.name, l.name, l."unique", l.origin, l.partial, x.name '
    "FROM sqlite_master m, pragma_index_list(m.name) l, pragma_index_xinfo(l.name) x "
    "WHERE m.type = 'table' AND x.\"key\" = 1 ORDER BY m.name, l.name, x.seqno"
)


def collect(session: Any) -> WorkloadData:
    data = WorkloadData(
        limitations=[
            "SQLite records no query statistics or index usage; only definitions were read."
        ]
    )
    data.tables = [TableStat(table=r[0]) for r in session._run_read(_TABLES, None, 2000).rows]
    indexes: dict[tuple[str, str], IndexStat] = {}
    for table, name, unique, origin, partial, column in session._run_read(
        _INDEXES, None, 5000
    ).rows:
        index = indexes.setdefault(
            (table, name),
            IndexStat(
                table=table, name=name, columns=[], unique=bool(unique),
                primary=origin == "pk", partial=bool(partial),
            ),
        )  # fmt: skip
        index.columns.append(column or "(expression)")
    data.indexes = list(indexes.values())
    return data
