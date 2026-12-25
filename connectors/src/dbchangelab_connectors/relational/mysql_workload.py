"""MySQL workload statistics from performance_schema statement digests."""

from __future__ import annotations

from typing import Any

from ..sdk.errors import AdapterError
from ..sdk.workload import IndexStat, TableStat, WorkloadData, limitation, merge_queries

MAX_ROWS = 2000
PS_PER_MS = 1_000_000_000  # performance_schema timers are picoseconds

_STATEMENTS = (
    "SELECT DIGEST_TEXT, COUNT_STAR, SUM_TIMER_WAIT, MIN_TIMER_WAIT, MAX_TIMER_WAIT, "
    "QUANTILE_95, QUANTILE_99, SUM_ROWS_SENT, SUM_ROWS_EXAMINED, SUM_NO_INDEX_USED, "
    "SUM_CREATED_TMP_DISK_TABLES FROM performance_schema.events_statements_summary_by_digest "
    "WHERE SCHEMA_NAME = DATABASE() AND DIGEST_TEXT IS NOT NULL ORDER BY SUM_TIMER_WAIT DESC"
)
_SINCE = (
    "SELECT MIN(FIRST_SEEN) FROM performance_schema.events_statements_summary_by_digest "
    "WHERE SCHEMA_NAME = DATABASE()"
)
_TABLES = (
    "SELECT TABLE_NAME, TABLE_ROWS FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME"
)
_INDEXES = (
    "SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME, NON_UNIQUE, INDEX_TYPE "
    "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() "
    "ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX"
)
_USAGE = (
    "SELECT OBJECT_NAME, INDEX_NAME, COUNT_STAR, COUNT_READ "
    "FROM performance_schema.table_io_waits_summary_by_index_usage "
    "WHERE OBJECT_SCHEMA = DATABASE()"
)


def collect(session: Any) -> WorkloadData:
    data = WorkloadData()

    def read(sql: str) -> list[list[Any]]:
        result = session._run_read(sql, None, MAX_ROWS)
        if result.truncated:
            data.limitations.append(f"Only the first {MAX_ROWS} rows of a statistics view read.")
        rows: list[list[Any]] = result.rows
        return rows

    usage: dict[tuple[str, str], int] = {}
    scans: dict[str, int] = {}
    known = True
    try:
        for table, index, count, reads in read(_USAGE):
            if index is None:
                scans[table] = int(reads)
            else:
                usage[(table, index)] = int(count)
    except AdapterError as exc:
        known = False
        data.limitations.append(limitation("Index usage", exc))
    data.tables = [
        TableStat(table=t, rows=rows, full_scan_rows=scans.get(t)) for t, rows in read(_TABLES)
    ]
    indexes: dict[tuple[str, str], IndexStat] = {}
    for table, name, column, non_unique, method in read(_INDEXES):
        index = indexes.get((table, name))
        if index is None:
            index = indexes[(table, name)] = IndexStat(
                table=table, name=name, columns=[], unique=not int(non_unique),
                primary=name == "PRIMARY", method=str(method).lower(),
                scans=usage.get((table, name), 0) if known else None,
            )  # fmt: skip
        index.columns.append(column or "(expression)")
    data.indexes = list(indexes.values())

    try:
        rows = read(_STATEMENTS)
        since = read(_SINCE)
    except AdapterError as exc:
        data.limitations.append(limitation("Query statistics", exc))
        return data
    data.stats_since = since[0][0].isoformat() if since and since[0][0] else None

    def ms(value: Any) -> float:
        return float(value) / PS_PER_MS

    data.queries, skipped = merge_queries(
        [
            (
                text,
                {
                    "calls": calls, "total_ms": ms(total), "mean_ms": ms(total) / max(calls, 1),
                    "min_ms": ms(low), "max_ms": ms(high), "p95_ms": ms(p95), "p99_ms": ms(p99),
                    "rows_returned": int(sent), "rows_examined": int(examined),
                    "no_index_used": int(no_index), "temp_disk": int(tmp),
                },
            )
            for text, calls, total, low, high, p95, p99, sent, examined, no_index, tmp in rows
        ],
        "mysql",
    )  # fmt: skip
    if not rows:
        data.limitations.append(
            "No statement digests for this database: performance_schema may be off or empty."
        )
    if skipped:
        data.limitations.append(
            f"{skipped} utility, system or unparsed statements are not included."
        )
    return data
