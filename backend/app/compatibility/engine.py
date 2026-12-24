"""Cross-version compatibility: which application version works with which schema version
(pure; no I/O).

Application versions are source scans; schema versions are the snapshot, the snapshot after a
proposed *expand* phase, and the snapshot after the migration. A cell is never reported as
compatible: the best result is ``no_issue_found``, and ``unknown`` when something in the
migration or the scan could not be checked.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, cast

from dbchangelab_analysis.migrations import MigrationOperation, OpKind

from app.changes.analyzer import analyse_operations, describe
from app.changes.schema import Column, Schema, Table
from app.changes.types import TypeChange, classify_change, parse_type
from app.graph.resolver import split_name

Status = Literal["breaks", "risk", "unknown", "no_issue_found", "not_evaluated"]
_RANK: dict[Status, int] = {
    "no_issue_found": 0, "unknown": 1, "not_evaluated": 1, "risk": 2, "breaks": 3,
}  # fmt: skip
VERSIONS = ("old", "transitional", "new")
MAX_ISSUES = 500


@dataclass(frozen=True)
class Usage:
    """One place where code uses a table (a source fact)."""

    table: str
    fields: tuple[str, ...]
    operation: str  # read, write, delete, maps, unknown
    certainty: str
    component_kind: str | None
    component: str | None
    path: str
    line: int


@dataclass
class AppVersion:
    service: str
    version: Literal["old", "new"]
    usages: list[Usage]
    complete: bool = True
    commit_sha: str | None = None
    repository: str | None = None


@dataclass
class Issue:
    code: str
    severity: Literal["breaks", "risk"]
    message: str
    service: str
    app_version: str
    schema_version: str
    table: str
    column: str | None
    component: str | None
    component_kind: str | None
    path: str
    line: int
    certainty: str
    repository: str | None = None
    commit_sha: str | None = None


@dataclass
class Changes:
    """What the migration changes beyond names: rules that newly restrict or reinterpret
    data, keyed by lower-case (table, column)."""

    required: set[tuple[str, str]] = field(default_factory=set)  # new NOT NULL, no default
    not_null: set[tuple[str, str]] = field(default_factory=set)
    nullable: set[tuple[str, str]] = field(default_factory=set)
    retyped: dict[tuple[str, str], str] = field(default_factory=dict)
    restricted: dict[str, list[str]] = field(default_factory=dict)  # table -> new constraints
    relaxed: dict[str, list[str]] = field(default_factory=dict)  # table -> dropped guarantees
    renamed: dict[tuple[str, str], str] = field(default_factory=dict)  # ("t","c"|"") -> new


def _leaf(name: str | None) -> str:
    parts = split_name(name or "")
    return parts[-1].lower() if parts else ""


def _required_add(op: MigrationOperation) -> bool:
    return (
        op.kind is OpKind.ADD_COLUMN
        and op.nullable is False
        and op.default in (None, "null")
        and op.generated is None
    )


def phase_of(op: MigrationOperation, old_type: str | None) -> Literal["expand", "contract", "?"]:
    """Whether code written for the old schema keeps working after the operation."""
    k = op.kind
    if k is OpKind.OPAQUE:
        return "?"
    if _required_add(op) or (k is OpKind.CREATE_INDEX and op.unique):
        return "contract"
    if k in (OpKind.ALTER_COLUMN_TYPE, OpKind.ALTER_COLUMN):
        before, after = parse_type(old_type), parse_type(op.type)
        if before is None or after is None:
            return "contract"
        change = classify_change(before, after)
        safe = change in (TypeChange.SAME, TypeChange.WIDENING) and op.nullable is not False
        return "expand" if safe else "contract"
    contract = {
        OpKind.DROP_TABLE, OpKind.DROP_COLUMN, OpKind.RENAME_TABLE, OpKind.RENAME_COLUMN,
        OpKind.TRUNCATE_TABLE, OpKind.SET_NOT_NULL, OpKind.ADD_CONSTRAINT,
        OpKind.DROP_CONSTRAINT, OpKind.DROP_DEFAULT, OpKind.DROP_OBJECT, OpKind.ALTER_OBJECT,
        OpKind.DATA_DELETE, OpKind.REBUILD_TABLE,
    }  # fmt: skip
    return "contract" if k in contract else "expand"


@dataclass
class Plan:
    """The schema versions and what differs between them."""

    schemas: dict[str, Schema]
    changes: dict[str, Changes]
    expand: list[MigrationOperation]
    contract: list[MigrationOperation]
    problems: list[str]
    steps: list[str]


def _collect(changes: Changes, op: MigrationOperation, old_type: str | None) -> None:
    table, column = _leaf(op.table), (op.column or "").lower()
    k = op.kind
    if _required_add(op):
        changes.required.add((table, column))
    elif k is OpKind.SET_NOT_NULL or (k is OpKind.ALTER_COLUMN and op.nullable is False):
        changes.not_null.add((table, column))
    elif k is OpKind.DROP_NOT_NULL:
        changes.nullable.add((table, column))
    if k in (OpKind.ALTER_COLUMN_TYPE, OpKind.ALTER_COLUMN):
        before, after = parse_type(old_type), parse_type(op.type)
        if after is not None and (
            before is None
            or classify_change(before, after) not in (TypeChange.SAME, TypeChange.WIDENING)
        ):
            changes.retyped[(table, column)] = f"{old_type or '?'} to {op.type}"
    if k is OpKind.ADD_CONSTRAINT or (k is OpKind.CREATE_INDEX and op.unique):
        what = (op.constraint or "unique").replace("_", " ")
        changes.restricted.setdefault(table, []).append(f"{what} ({', '.join(op.columns)})")
    if k is OpKind.DROP_CONSTRAINT:
        changes.relaxed.setdefault(table, []).append(f"constraint {op.name}")
    if k is OpKind.RENAME_COLUMN and op.new_name:
        changes.renamed[(table, column)] = op.new_name
    if k is OpKind.RENAME_TABLE and op.new_name:
        changes.renamed[(table, "")] = op.new_name


def plan(
    operations: list[MigrationOperation], new_schema: Callable[[], Schema], version: tuple[int, ...]
) -> Plan:
    """``new_schema`` returns a fresh copy of the snapshot each time."""
    old, new, transitional = new_schema(), new_schema(), new_schema()
    analysed = analyse_operations(operations, new.engine, version, new)
    result = Plan(
        {"old": old, "transitional": transitional, "new": new},
        {v: Changes() for v in VERSIONS}, [], [], [], [],
    )  # fmt: skip
    for a in analysed:
        op = a.op
        if a.status == "conflict":
            result.problems.append(f"line {op.line}: {describe(op)}: {a.status_detail}")
            continue
        if a.status == "already_applied":
            continue
        phase = phase_of(op, a.old_type)
        if phase == "?":
            result.problems.append(f"line {op.line}: not analysed: {op.note}")
            continue
        if op.conditional:
            result.problems.append(f"line {op.line}: {describe(op)} runs only on some code paths")
        _collect(result.changes["new"], op, a.old_type)
        (result.expand if phase == "expand" else result.contract).append(op)
        _expand(transitional, op, phase, result.steps)
    return result


def _expand(schema: Schema, op: MigrationOperation, phase: str, steps: list[str]) -> None:
    """Apply the backward-compatible form of an operation and record the sequence."""
    table = schema.table(op.table)
    what = describe(op)
    k = op.kind
    if phase == "expand":
        schema.apply(op, table)
        steps.append(f"expand: {what}")
        return
    if _required_add(op):
        relaxed = op.model_copy(update={"nullable": True})
        schema.apply(relaxed, table)
        steps.insert(_first_contract(steps), f"expand: add {op.table}.{op.column} as nullable")
        steps.append(f"contract: backfill {op.table}.{op.column}, then make it NOT NULL")
    elif k is OpKind.RENAME_COLUMN and table is not None and op.new_name:
        source = table.columns.get((op.column or "").lower())
        if source is not None:
            table.columns[op.new_name.lower()] = Column(op.new_name, source.type, True)
        steps.insert(
            _first_contract(steps),
            f"expand: add {op.table}.{op.new_name} beside {op.column}, write both and backfill",
        )
        steps.append(f"contract: drop {op.table}.{op.column}")
    elif k is OpKind.RENAME_TABLE and table is not None and op.new_name:
        copy = Table(
            _leaf(op.new_name), table.schema, table.key, table.kind, columns=dict(table.columns)
        )
        schema.tables.setdefault(copy.name.lower(), []).append(copy)
        steps.insert(
            _first_contract(steps),
            f"expand: make {op.new_name} available beside {op.table} (a view or a copy kept in "
            "step)",
        )
        steps.append(f"contract: remove {op.table}")
    elif k in (OpKind.ALTER_COLUMN_TYPE, OpKind.ALTER_COLUMN):
        steps.insert(
            _first_contract(steps),
            f"expand: add a new column of the new type beside {op.table}.{op.column}, write "
            "both and backfill",
        )
        steps.append(f"contract: switch to the new column and drop {op.table}.{op.column}")
    else:
        steps.append(f"contract: {what}")


def _first_contract(steps: list[str]) -> int:
    return next((i for i, s in enumerate(steps) if not s.startswith("expand:")), len(steps))


def _find(schema: Schema, name: str) -> tuple[Table | None, bool]:
    """(the table, whether any table has this name at all)."""
    table = schema.table(name)
    if table is not None:
        return table, True
    parts = split_name(name)
    same = schema.tables.get(_leaf(name), [])
    if len(parts) >= 2:  # a qualified name matches only tables of that schema
        same = [t for t in same if (t.schema or "").lower() == parts[-2].lower()]
    return None, bool(same)


def check(
    app: AppVersion,
    schema_version: str,
    plan_: Plan,
    known: set[tuple[str, str]],
) -> tuple[list[Issue], set[tuple[str, str]]]:
    """(issues caused by the change, names that match no schema version).

    ``known`` holds the (table, column) names the old application already uses without a match,
    so they are reported as existing mismatches rather than blamed on the migration."""
    schema = plan_.schemas[schema_version]
    old, new = plan_.schemas["old"], plan_.schemas["new"]
    changes = plan_.changes[schema_version]
    issues: list[Issue] = []
    unmatched: set[tuple[str, str]] = set()
    named: dict[str, set[str]] = {}
    for u in app.usages:
        named.setdefault(_leaf(u.table), set()).update(f.lower() for f in u.fields)

    def add(code: str, severity: str, u: Usage, column: str | None, message: str) -> None:
        if u.certainty == "uncertain" and severity == "breaks":
            severity = "risk"
        issues.append(
            Issue(
                code, "breaks" if severity == "breaks" else "risk", message, app.service,
                app.version, schema_version, u.table, column, u.component, u.component_kind,
                u.path, u.line, u.certainty, app.repository, app.commit_sha,
            )
        )  # fmt: skip

    for u in app.usages:
        t = _leaf(u.table)
        table, exists = _find(schema, u.table)
        if table is None:
            if exists:
                add("ambiguous_table", "risk", u, None, f"Several tables are named {u.table}.")
                continue
            elsewhere = _find(old, u.table)[1] or _find(new, u.table)[1]
            if elsewhere:
                renamed = plan_.changes["new"].renamed.get((t, ""))
                why = f" It is renamed to {renamed}." if renamed else ""
                add("missing_table", "breaks", u, None,
                    f"Uses the table {u.table}, which this schema does not have.{why}")  # fmt: skip
            else:
                unmatched.add((u.table.lower(), ""))
                if app.version == "new" and (u.table.lower(), "") not in known:
                    add("unknown_table", "risk", u, None,
                        f"Uses {u.table}, which neither the database nor the migration has. "
                        "A migration may be missing, or it lives in another database.")  # fmt: skip
            continue
        for name in u.fields:
            c = name.lower()
            if c == "*":
                continue
            if c not in table.columns:
                sides = [_find(s, u.table)[0] for s in (old, new)]
                if any(s is not None and c in s.columns for s in sides):
                    renamed = plan_.changes["new"].renamed.get((t, c))
                    why = f" It is renamed to {renamed}." if renamed else ""
                    message = f"Uses {u.table}.{name}, which this schema does not have.{why}"
                    add("missing_column", "breaks", u, name, message)
                else:
                    unmatched.add((u.table.lower(), c))
                    if app.version == "new" and (u.table.lower(), c) not in known:
                        add("unknown_column", "risk", u, name,
                            f"Uses {u.table}.{name}, which neither the database nor the "
                            "migration has.")  # fmt: skip
                continue
            if (t, c) in changes.retyped:
                add("type_changed", "risk", u, name,
                    f"{u.table}.{name} changes type ({changes.retyped[(t, c)]}).")  # fmt: skip
            if (t, c) in changes.nullable and u.operation in ("read", "maps"):
                add("may_read_null", "risk", u, name,
                    f"{u.table}.{name} may now hold NULL.")  # fmt: skip
            if (t, c) in changes.not_null and u.operation in ("write", "maps"):
                add("null_rejected", "risk", u, name,
                    f"Writing NULL to {u.table}.{name} is now rejected.")  # fmt: skip
        if u.operation in ("write", "maps"):
            for table_name, column in changes.required:
                if table_name == t and column not in named[t]:
                    add("insert_without_required", "risk", u, column,
                        f"{u.table}.{column} becomes required and this code does not set it: "
                        "an insert from here fails.")  # fmt: skip
            for rule in changes.restricted.get(t, []):
                add("new_constraint", "risk", u, None,
                    f"Writes must now satisfy {rule} on {u.table}.")  # fmt: skip
            for rule in changes.relaxed.get(t, []):
                add("guarantee_removed", "risk", u, None,
                    f"{u.table} no longer enforces {rule}.")  # fmt: skip
        if not u.fields and u.operation != "delete":
            # The code names no columns (SELECT *, an ORM query): a removed one may matter.
            before = _find(old, u.table)[0]
            gone = sorted(set(before.columns) - set(table.columns)) if before else []
            if gone:
                add("removed_column_possible", "risk", u, None,
                    f"Uses {u.table} without naming columns; {', '.join(gone)} is not in this "
                    "schema.")  # fmt: skip
    return _distinct(issues), unmatched


def _distinct(issues: Iterable[Issue]) -> list[Issue]:
    seen: dict[tuple[Any, ...], Issue] = {}
    for i in issues:
        seen.setdefault((i.code, i.table, i.column, i.path, i.line, i.message), i)
    return list(seen.values())


def worst(statuses: Iterable[Status]) -> Status:
    return max(statuses, key=lambda s: _RANK[s], default="not_evaluated")


SCENARIOS = (
    ("migration_first", "Migrate, then roll out the new application",
     (("old", "old", "before"), ("old", "new", "migrated; old instances and workers still run"),
      ("new", "new", "rolled out"))),
    ("application_first", "Roll out the new application, then migrate",
     (("old", "old", "before"), ("new", "old", "new instances run before the migration"),
      ("new", "new", "migrated"))),
    ("expand_contract", "Expand, roll out, then contract",
     (("old", "old", "before"), ("old", "transitional", "expanded; old application"),
      ("new", "transitional", "rolling out"), ("new", "new", "contracted"))),
)  # fmt: skip


def evaluate(plan_: Plan, apps: list[AppVersion]) -> dict[str, Any]:
    """The matrix, the scenarios and their issues."""
    services = sorted({a.service for a in apps})
    by_version = {(a.service, a.version): a for a in apps}
    known: dict[str, set[tuple[str, str]]] = {}
    for service in services:
        app = by_version.get((service, "old"))
        known[service] = check(app, "old", plan_, set())[1] if app else set()

    matrix: list[dict[str, Any]] = []
    issues: list[Issue] = []
    cells: dict[tuple[str, str, str], Status] = {}
    mismatches: list[str] = []
    for service in services:
        for version in ("old", "new"):
            app = by_version.get((service, version))
            row: dict[str, Any] = {"service": service, "app_version": version, "cells": {}}
            for schema_version in VERSIONS:
                status: Status = "not_evaluated"
                count = 0
                if app is not None:
                    found, unmatched = check(app, schema_version, plan_, known[service])
                    if schema_version == "old" and version == "old":
                        mismatches += [
                            f"{service}: {t}{'.' + c if c else ''} is used by the code but not "
                            "in the snapshot" for t, c in sorted(unmatched)
                        ]  # fmt: skip
                    incomplete = not app.complete or bool(plan_.problems)
                    status = worst(
                        [i.severity for i in found]
                        + [
                            "unknown"
                            if incomplete and schema_version != "old"
                            else "no_issue_found"
                        ]
                    )
                    if not app.complete and schema_version == "old":
                        status = worst([status, "unknown"])
                    count = len(found)
                    issues += found
                cells[(service, version, schema_version)] = status
                row["cells"][schema_version] = {"status": status, "issues": count}
            matrix.append(row)

    scenarios = []
    for code, title, path in SCENARIOS:
        steps = []
        for app_version, schema_version, label in path:
            status = worst([cells[(s, app_version, schema_version)] for s in services])
            steps.append(
                {"app_version": app_version, "schema_version": schema_version, "label": label,
                 "status": status,
                 "blocking_services": [
                     s for s in services
                     if cells[(s, app_version, schema_version)] in ("breaks", "risk")
                 ]}
            )  # fmt: skip
        # The starting state is reported but is not the change's doing.
        verdict = worst([cast("Status", s["status"]) for s in steps[1:]])
        jobs = sorted(
            {
                i.component or i.path
                for i in issues
                if i.component_kind == "job"
                and i.app_version == "old"
                and any(
                    s["app_version"] == "old" and s["schema_version"] == i.schema_version
                    for s in steps[1:]
                )
            }
        )
        scenarios.append(
            {"code": code, "title": title, "verdict": verdict, "steps": steps,
             "background_jobs_at_risk": jobs}
        )  # fmt: skip

    recommended = next((s["code"] for s in scenarios if s["verdict"] == "no_issue_found"), None)
    issues.sort(key=lambda i: (i.severity != "breaks", i.service, i.app_version, i.path, i.line))
    return {
        "matrix": matrix,
        "scenarios": scenarios,
        "recommended": recommended,
        "issues": [asdict(i) for i in issues[:MAX_ISSUES]],
        "issue_count": len(issues),
        "existing_mismatches": sorted(set(mismatches)),
        "expand": [describe(o) for o in plan_.expand],
        "contract": [describe(o) for o in plan_.contract],
        "sequence": plan_.steps,
        "problems": plan_.problems,
    }
