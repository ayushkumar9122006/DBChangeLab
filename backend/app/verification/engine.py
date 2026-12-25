"""What happened after a deployment, compared with before it and with the prediction (pure)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_analysis.migrations import MigrationOperation, OpKind

from app.changes.schema import Schema, Table
from app.changes.types import parse_type
from app.graph.resolver import split_name

MIN_CALLS = 5  # fewer new calls than this say nothing about latency
FACTOR, MIN_DELTA_MS = 1.5, 1.0
MAX_ITEMS = 50


def _exists(op: MigrationOperation, table: Table | None, schema: Schema) -> bool | None:
    """Whether the operation's effect is visible in the schema; None: it cannot be told."""
    k = op.kind
    if k is OpKind.CREATE_TABLE:
        return schema.table(op.table) is not None
    if k is OpKind.DROP_TABLE:
        return table is None
    if k is OpKind.RENAME_TABLE:
        return table is None and schema.table(op.new_name) is not None
    if k is OpKind.DROP_INDEX:
        return schema.index_owner(op.name) is None if op.name else None
    if table is None:
        return False
    column = (op.column or "").lower()
    current = table.columns.get(column)
    result: bool | None = None
    if k is OpKind.ADD_COLUMN:
        result = current is not None
    elif k is OpKind.DROP_COLUMN:
        result = current is None
    elif k is OpKind.RENAME_COLUMN:
        result = current is None and (op.new_name or "").lower() in table.columns
    elif k is OpKind.ALTER_COLUMN_TYPE:
        result = current is not None and parse_type(current.type) == parse_type(op.type)
    elif k in (OpKind.SET_NOT_NULL, OpKind.DROP_NOT_NULL) and current is not None:
        result = current.nullable is (k is OpKind.DROP_NOT_NULL)
    elif k is OpKind.CREATE_INDEX and op.name:
        result = op.name.lower() in table.indexes
    elif k in (OpKind.ADD_CONSTRAINT, OpKind.DROP_CONSTRAINT) and op.name:
        present = op.name.lower() in table.constraints or op.name.lower() in table.indexes
        result = present is (k is OpKind.ADD_CONSTRAINT)
    return result


def applied(operations: list[MigrationOperation], schema: Schema) -> list[dict[str, Any]]:
    ignored = {OpKind.TRANSACTION, OpKind.SESSION, OpKind.METADATA}
    out = []
    for op in operations:
        if op.kind in ignored:
            continue
        found = _exists(op, schema.table(op.table), schema)
        state = "unconfirmed" if found is None else "applied" if found else "not_applied"
        what = " ".join(x for x in (op.kind.value.replace("_", " "), op.table, op.column) if x)
        out.append({"operation": what if not op.name else f"{what} {op.name}", "state": state})
    return out


def _leaf(name: str | None) -> str:
    parts = split_name(name or "")
    return parts[-1].lower() if parts else ""


def _explains(  # noqa: PLR0911 - one return per kind of operation
    op: MigrationOperation, change: dict[str, Any]
) -> bool:
    """Whether a structural difference is one the operation should cause."""
    path = [str(p).lower() for p in change["path"]]
    kind, name = str(change["kind"]), path[-1]
    tables = {_leaf(op.table)} | ({_leaf(op.new_name)} if op.kind is OpKind.RENAME_TABLE else set())
    if op.kind is OpKind.DROP_INDEX:
        return kind == "index" and name == _leaf(op.name)
    if op.table is None or not tables & set(path):
        return False
    if op.kind in (OpKind.CREATE_TABLE, OpKind.DROP_TABLE, OpKind.RENAME_TABLE,
                   OpKind.REBUILD_TABLE):  # fmt: skip
        return True  # the table and everything in it
    if kind == "column":
        return name in {(op.column or "").lower(), (op.new_name or "").lower()}
    if op.kind is OpKind.CREATE_INDEX:
        return kind == "index" and (not op.name or name == op.name.lower())
    if op.kind in (OpKind.ADD_CONSTRAINT, OpKind.DROP_CONSTRAINT):
        return not op.name or name == op.name.lower()
    # Indexes and constraints on a column that is dropped or renamed go with it.
    return op.kind in (OpKind.DROP_COLUMN, OpKind.RENAME_COLUMN) and kind != "table"


def unexpected(operations: list[MigrationOperation], changes: list[dict[str, Any]]) -> list[str]:
    return [
        f"{c['change']} {c['kind']} {'.'.join(c['path'])}"
        for c in changes
        if c["structural"] and not any(_explains(op, c) for op in operations)
    ][:MAX_ITEMS]


def queries(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Mean latency per query before, and in the window between the two captures. The
    statistics are cumulative, so the window is the difference unless they were reset."""
    base = {q["fingerprint"]: q for q in before["queries"]}
    reset = before.get("stats_since") != after.get("stats_since") or any(
        q["calls"] < base[q["fingerprint"]]["calls"]
        for q in after["queries"]
        if q["fingerprint"] in base
    )
    compared, new, quiet = [], 0, 0
    for q in after["queries"]:
        old = base.get(q["fingerprint"])
        calls, total = q["calls"], q["total_ms"]
        if old is None:
            new += 1
            continue
        if not reset:
            calls, total = calls - old["calls"], total - old["total_ms"]
        if calls < MIN_CALLS or not old["calls"]:
            quiet += 1
            continue
        was, now = old["total_ms"] / old["calls"], total / calls
        state = "similar"
        if now >= was * FACTOR and now - was >= MIN_DELTA_MS:
            state = "regressed"
        elif was >= now * FACTOR and was - now >= MIN_DELTA_MS:
            state = "improved"
        compared.append(
            {"text": q["text"][:500], "before_ms": round(was, 3), "after_ms": round(now, 3),
             "calls": calls, "state": state}
        )  # fmt: skip
    order = ["regressed", "improved", "similar"]
    compared.sort(key=lambda c: (order.index(c["state"]), -c["calls"]))
    return {
        "compared": compared[:MAX_ITEMS], "regressed": sum(c["state"] == "regressed"
                                                          for c in compared),
        "new_queries": new, "too_few_calls": quiet, "statistics_reset": reset,
    }  # fmt: skip


def contracts(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, Any]:
    held = {r["contract_id"]: r["outcome"] for r in before}
    newly: list[str] = []
    still: list[str] = []
    errors: list[str] = []
    for result in after:
        was = held.get(result["contract_id"])
        if result["outcome"] == "violated":
            (still if was == "violated" else newly).append(result["name"])
        elif result["outcome"] != "passed":
            errors.append(result["name"])
    missing = sorted(set(held) - {r["contract_id"] for r in after})
    return {"newly_violated": newly, "already_violated": still, "not_checked": errors,
            "checked": len(after), "no_longer_run": len(missing)}  # fmt: skip


def prediction(predicted: dict[str, Any], actual_s: float | None) -> dict[str, Any]:
    span = predicted.get("duration_s")
    position = None
    if span and actual_s is not None:
        position = "below" if actual_s < span[0] else "above" if actual_s > span[1] else "within"
    return {"verdict": predicted["verdict"], "duration_s": span, "actual_duration_s": actual_s,
            "duration_result": position}  # fmt: skip


def error_rate(before: float | None, after: float | None) -> dict[str, Any] | None:
    """Figures the person reports; DBChangeLab does not measure errors."""
    if before is None or after is None:
        return None
    increased = after > before * FACTOR and after - before >= 0.1
    return {"before_pct": before, "after_pct": after, "increased": increased}


Add = Callable[[str, str], None]


def _schema_reasons(run: dict[str, Any], add: Add) -> None:
    states = [o["state"] for o in run["operations"]]
    for op in run["operations"]:
        if op["state"] == "not_applied":
            add("fail", f"Not visible in the schema: {op['operation']}.")
    if "unconfirmed" in states:
        count = states.count("unconfirmed")
        add("inconclusive", f"{count} statement(s) cannot be confirmed from the schema.")
    if run["operations_checked"] is False:
        add("inconclusive", "This analysis predates verification; analyse the change again.")
    if run["snapshot_complete"] is False:
        add("inconclusive", "A snapshot is incomplete.")
    for change in run["unexpected_changes"]:
        add("warning", f"Unexpected schema change: {change}.")


def _behaviour_reasons(run: dict[str, Any], add: Add) -> None:
    found = run["contracts"]
    if found is None:
        add("inconclusive", "No data contract run both before and after.")
    else:
        for name in found["newly_violated"]:
            add("fail", f"Contract newly violated: {name}.")
        if found["not_checked"]:
            names = ", ".join(found["not_checked"][:5])
            add("inconclusive", f"Contracts that could not be checked: {names}.")
        if found["no_longer_run"]:
            count = found["no_longer_run"]
            add("inconclusive", f"{count} contract(s) of the baseline were not run again.")
    stats = run["queries"]
    if stats is None:
        add("inconclusive", "No workload capture both before and after.")
    elif stats["regressed"]:
        add("warning", f"{stats['regressed']} query(ies) became slower.")
    elif not stats["compared"] and not stats["new_queries"] and not stats["too_few_calls"]:
        add("inconclusive", "The captures contain no query statistics to compare.")
    elif not stats["compared"]:
        add("inconclusive", f"No query had {MIN_CALLS} calls since the baseline.")
    errors = run["error_rate"]
    if errors and errors["increased"]:
        add("fail", f"Reported error rate rose from {errors['before_pct']}% to "
            f"{errors['after_pct']}%.")  # fmt: skip
    if run["prediction"]["duration_result"] == "above":
        add("warning", "The deployment took longer than predicted.")


def outcome(run: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
    reasons: list[dict[str, str]] = []

    def add(level: str, detail: str) -> None:
        reasons.append({"level": level, "detail": detail})

    _schema_reasons(run, add)
    _behaviour_reasons(run, add)
    order = ["fail", "inconclusive", "warning"]
    reasons.sort(key=lambda r: order.index(r["level"]))
    return (reasons[0]["level"] if reasons else "pass"), reasons
