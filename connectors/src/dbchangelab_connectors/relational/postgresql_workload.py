"""PostgreSQL workload statistics: pg_stat_statements and the statistics views."""

from __future__ import annotations

from typing import Any

from ..sdk.errors import AdapterError
from ..sdk.workload import IndexStat, TableStat, WorkloadData, limitation, merge_queries

MAX_ROWS = 1000

_EXTENSION = (
    "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace "
    "WHERE e.extname = 'pg_stat_statements'"
)
_TABLES = (
    "SELECT schemaname, relname, n_live_tup, seq_scan, seq_tup_read FROM pg_stat_user_tables "
    "ORDER BY seq_tup_read DESC NULLS LAST"
)
_INDEXES = (
    "SELECT n.nspname, t.relname, i.relname, "
    "ARRAY(SELECT pg_get_indexdef(x.indexrelid, k, true) "
    "      FROM generate_series(1, x.indnkeyatts) AS k), "
    "x.indisunique, x.indisprimary, x.indpred IS NOT NULL, am.amname, s.idx_scan, "
    "pg_relation_size(x.indexrelid) "
    "FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid "
    "JOIN pg_class t ON t.oid = x.indrelid JOIN pg_namespace n ON n.oid = t.relnamespace "
    "JOIN pg_am am ON am.oid = i.relam "
    "JOIN pg_stat_user_indexes s ON s.indexrelid = x.indexrelid "
    "ORDER BY n.nspname, t.relname, i.relname"
)


def collect(session: Any) -> WorkloadData:
    data = WorkloadData()

    def read(sql: str) -> list[list[Any]]:
        result = session._run_read(sql, None, MAX_ROWS)
        if result.truncated:
            data.limitations.append(f"Only the first {MAX_ROWS} rows of a statistics view read.")
        rows: list[list[Any]] = result.rows
        return rows

    data.tables = [
        TableStat(table=f"{s}.{t}", rows=rows, full_scans=scans, full_scan_rows=read_)
        for s, t, rows, scans, read_ in read(_TABLES)
    ]
    data.indexes = [
        IndexStat(
            table=f"{s}.{t}", name=name, columns=[c.strip('"') for c in columns], unique=unique,
            primary=primary, partial=partial, method=method, scans=scans, size_bytes=size,
        )
        for s, t, name, columns, unique, primary, partial, method, scans, size in read(_INDEXES)
    ]  # fmt: skip
    reset = read("SELECT stats_reset FROM pg_stat_database WHERE datname = current_database()")
    data.stats_since = reset[0][0].isoformat() if reset and reset[0][0] else None

    found = read(_EXTENSION)
    if not found:
        data.limitations.append(
            "Query statistics not available: the pg_stat_statements extension is not installed "
            "in this database."
        )
        return data
    schema = '"' + str(found[0][0]).replace('"', '""') + '"'
    # Only the schema name, read from the catalog and quoted, is interpolated.
    statements = (
        "SELECT query, calls, total_exec_time, mean_exec_time, min_exec_time, max_exec_time, "  # noqa: S608
        "stddev_exec_time, rows, shared_blks_hit, shared_blks_read, temp_blks_written "
        f"FROM {schema}.pg_stat_statements s JOIN pg_database d ON d.oid = s.dbid "
        "WHERE d.datname = current_database() ORDER BY total_exec_time DESC"
    )
    try:
        rows = read(statements)
    except AdapterError as exc:
        data.limitations.append(limitation("Query statistics", exc))
        return data
    hidden = sum(1 for r in rows if r[0] == "<insufficient privilege>")
    if hidden:
        data.limitations.append(
            f"{hidden} statements of other roles are hidden; grant pg_read_all_stats to see them."
        )
    data.queries, skipped = merge_queries(
        [
            (
                r[0],
                {
                    "calls": r[1], "total_ms": r[2], "mean_ms": r[3], "min_ms": r[4],
                    "max_ms": r[5], "stddev_ms": r[6], "rows_returned": r[7],
                    "cache_hit_blocks": r[8], "read_blocks": r[9], "temp_disk": r[10],
                },
            )
            for r in rows
            if r[0] and r[0] != "<insufficient privilege>"
        ],
        "postgres",
    )  # fmt: skip
    if skipped:
        data.limitations.append(
            f"{skipped} utility, system or unparsed statements are not included."
        )
    return data
