"""Static analysis of a migration against a schema snapshot (pure; no I/O).

Severity says how much a finding matters if it is right; ``confidence`` says how much the
analysis knows. Nothing is executed. A result with skipped or partial checks is never
reported as risk-free (see :func:`risk_level`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any, Literal

from dbchangelab_analysis.migrations import MigrationOperation, OpKind

from app.changes.behaviour import (
    SUPPORTED_ENGINES,
    Behaviour,
    Context,
    behaviour,
    sqlite_rejects,
)
from app.changes.schema import Column, Schema, Table, index_columns
from app.changes.types import TypeChange, classify_change, parse_type

ANALYSIS_VERSION = "1.0.0"
SMALL_TABLE_ROWS = 10_000


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


SEVERITY_RANK = {s: i for i, s in enumerate(reversed(list(Severity)), 1)}
Status = Literal["applies", "already_applied", "conflict", "new_object", "unknown"]


@dataclass
class Finding:
    code: str
    severity: Severity
    title: str
    detail: str
    recommendation: str | None = None
    operation: int | None = None
    confidence: Literal["high", "medium", "low"] = "high"
    evidence: list[str] = field(default_factory=list)


@dataclass
class Analysed:
    index: int
    op: MigrationOperation
    status: Status
    status_detail: str | None
    behaviour: Behaviour | None
    table: Table | None  # as it was before the operation (None: unknown or not a table op)
    table_label: str | None
    table_key: str | None
    column_key: str | None
    index_columns: list[str]
    rows: int | None
    old_type: str | None = None
    old_nullable: bool | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "kind": self.op.kind.value,
            "line": self.op.line,
            "description": describe(self.op),
            "table": self.table_label,
            "column": self.op.column,
            "status": self.status,
            "status_detail": self.status_detail,
            "behaviour": asdict(self.behaviour) if self.behaviour else None,
            "estimated_rows": self.rows,
        }


def describe(op: MigrationOperation) -> str:
    what = op.kind.value.replace("_", " ")
    if op.kind is OpKind.OPAQUE:
        return f"not analysed: {op.note}"
    target = ".".join(x for x in (op.table, op.column) if x) or op.name or ""
    extra = ""
    if op.new_name:
        extra = f" to {op.new_name}"
    elif op.type:
        extra = f" ({op.type})"
    elif op.kind in (OpKind.CREATE_INDEX, OpKind.DROP_INDEX) and op.name:
        target = f"{op.name}" + (f" on {op.table}" if op.table else "")
    elif op.constraint and op.kind in (OpKind.ADD_CONSTRAINT, OpKind.DROP_CONSTRAINT):
        what = f"{what.split()[0]} {op.constraint.replace('_', ' ')} constraint"
    return f"{what} {target}{extra}".strip()


# Operations that change an object that must already exist.
_NEEDS_TABLE = {
    OpKind.DROP_TABLE, OpKind.RENAME_TABLE, OpKind.TRUNCATE_TABLE, OpKind.REBUILD_TABLE,
    OpKind.ADD_COLUMN, OpKind.DROP_COLUMN, OpKind.RENAME_COLUMN, OpKind.ALTER_COLUMN_TYPE,
    OpKind.ALTER_COLUMN, OpKind.SET_NOT_NULL, OpKind.DROP_NOT_NULL, OpKind.SET_DEFAULT,
    OpKind.DROP_DEFAULT, OpKind.CREATE_INDEX, OpKind.ADD_CONSTRAINT, OpKind.DROP_CONSTRAINT,
    OpKind.VALIDATE_CONSTRAINT, OpKind.DATA_INSERT, OpKind.DATA_UPDATE, OpKind.DATA_DELETE,
}  # fmt: skip
_NEEDS_COLUMN = {
    OpKind.DROP_COLUMN, OpKind.RENAME_COLUMN, OpKind.ALTER_COLUMN_TYPE, OpKind.ALTER_COLUMN,
    OpKind.SET_NOT_NULL, OpKind.DROP_NOT_NULL, OpKind.SET_DEFAULT, OpKind.DROP_DEFAULT,
}  # fmt: skip
_DDL: set[OpKind] = set(OpKind) - {
    OpKind.DATA_INSERT, OpKind.DATA_UPDATE, OpKind.DATA_DELETE, OpKind.TRANSACTION,
    OpKind.SESSION, OpKind.OPAQUE,
}  # fmt: skip


def _state(
    op: MigrationOperation, schema: Schema, table: Table | None
) -> tuple[Status, str | None]:
    """Whether the operation fits the schema as the snapshot (plus earlier operations) has
    it."""
    k = op.kind
    if k is OpKind.CREATE_TABLE:
        if (found := schema.table(op.table)) is not None:
            if op.columns and {c.lower() for c in op.columns} <= set(found.columns):
                return "already_applied", "a table with these columns already exists"
            if op.if_exists:
                return "already_applied", "the table exists; IF NOT EXISTS skips it"
            return "conflict", "a table with this name already exists"
        return "new_object", None
    if k is OpKind.DROP_INDEX:
        if op.name and schema.index_owner(op.name) is not None:
            return "applies", None
        if op.if_exists:
            return "already_applied", "no such index; IF EXISTS skips it"
        return "conflict", "no index of this name is in the snapshot"
    if k not in _NEEDS_TABLE:
        return "unknown", None
    if table is None:
        if k is OpKind.DROP_TABLE and op.if_exists:
            return "already_applied", "the table does not exist; IF EXISTS skips it"
        if k is OpKind.RENAME_TABLE and schema.table(op.new_name) is not None:
            return "already_applied", "the table already has the new name"
        return "conflict", "the table is not in the snapshot (or its name is ambiguous)"
    if table.new:
        return "new_object", "the table is created by this migration"
    column = (op.column or "").lower()
    current = table.columns.get(column)
    if k is OpKind.ADD_COLUMN and current is not None:
        return "already_applied", "the column already exists"
    if k is OpKind.RENAME_COLUMN and current is None:
        if (op.new_name or "").lower() in table.columns:
            return "already_applied", "the column already has the new name"
        return "conflict", "the column is not in the snapshot"
    if k in _NEEDS_COLUMN and current is None:
        if k is OpKind.DROP_COLUMN and op.if_exists:
            return "already_applied", "the column does not exist; IF EXISTS skips it"
        return "conflict", "the column is not in the snapshot"
    if current is not None:
        if k is OpKind.SET_NOT_NULL and current.nullable is False:
            return "already_applied", "the column is already NOT NULL"
        if k is OpKind.DROP_NOT_NULL and current.nullable is True:
            return "already_applied", "the column is already nullable"
        if k is OpKind.ALTER_COLUMN_TYPE and parse_type(current.type) == parse_type(op.type):
            return "already_applied", "the column already has this type"
    if k is OpKind.CREATE_INDEX and op.name and op.name.lower() in table.indexes:
        same = index_columns(table.indexes[op.name.lower()][2]) == op.columns
        if op.if_exists or same:
            return "already_applied", "the index already exists"
        return "conflict", "an index with this name and other columns exists"
    return "applies", None


def analyse_operations(
    operations: list[MigrationOperation],
    engine: str,
    version: tuple[int, ...],
    schema: Schema | None,
) -> list[Analysed]:
    out: list[Analysed] = []
    for i, stated in enumerate(operations):
        op = stated
        if op.type_mysql and engine in ONLINE_DDL:
            op = op.model_copy(update={"type": op.type_mysql})
        table: Table | None = None
        status: Status = "unknown"
        detail: str | None = None
        current: Column | None = None
        rows: int | None = None
        columns = list(op.columns)
        if schema is not None:
            table = schema.table(op.table)
            if table is None and op.kind is OpKind.DROP_INDEX and op.name:
                table = schema.index_owner(op.name)
                if table is not None and op.name:
                    found = table.indexes.get(op.name.split(".")[-1].lower())
                    columns = index_columns(found[2]) if found else []
            status, detail = _state(op, schema, table)
            if table is not None:
                current = table.columns.get((op.column or "").lower())
                rows = table.rows
        context = Context(
            engine,
            version,
            old_type=parse_type(current.type) if current else None,
            old_nullable=current.nullable if current else None,
            charset_bytes=1 if current and (current.collation or "").startswith("latin1") else 4,
        )
        how = behaviour(op, context)
        if table is not None and table.new:
            how = None  # a table this migration creates holds no rows and has no users
        out.append(
            Analysed(
                i, op, status, detail, how, table,
                table.qualified if table else op.table,
                table.key if table else None,
                current.key if current else None,
                columns, rows, current.type if current else None,
                current.nullable if current else None,
            )
        )  # fmt: skip
        if schema is not None and status not in ("conflict", "already_applied"):
            schema.apply(op, table)
    return out


# -- findings -------------------------------------------------------------------------------
def _size(a: Analysed) -> tuple[str, str]:
    if a.rows is None:
        return "The table's size is not known.", "medium"
    return f"The snapshot estimates {a.rows:,} rows.", "high"


def _by_size(a: Analysed, large: Severity) -> Severity:
    return Severity.LOW if a.rows is not None and a.rows < SMALL_TABLE_ROWS else large


def _operation_findings(a: Analysed, engine: str, schema: Schema | None) -> list[Finding]:
    op, k = a.op, a.op.kind
    out: list[Finding] = []
    name = a.table_label or "?"
    existing = not (a.table is not None and a.table.new)
    size, size_confidence = _size(a)

    def add(code: str, severity: Severity, title: str, detail: str, **kw: Any) -> None:
        out.append(Finding(code, severity, title, detail, operation=a.index, **kw))

    if k is OpKind.OPAQUE:
        add("not_analysed", Severity.MEDIUM, "Part of the migration was not analysed",
            f"Line {op.line}: {op.note}. Its effect is unknown.",
            recommendation="Review this part by hand.", confidence="low")  # fmt: skip
        return out
    if a.status == "conflict":
        add("conflict", Severity.HIGH, "Does not fit the current schema",
            f"{describe(op)}: {a.status_detail}. The statement is likely to fail.",
            recommendation="Take a new snapshot if the database changed; otherwise correct "
            "the migration.", confidence="medium")  # fmt: skip
        return out
    if a.status == "already_applied":
        add("already_applied", Severity.INFO, "Already present in the snapshot",
            f"{describe(op)}: {a.status_detail}.", confidence="medium")  # fmt: skip
        return out
    if not existing:
        return out

    # -- data loss --
    if k in (OpKind.DROP_TABLE, OpKind.TRUNCATE_TABLE):
        verb = "Drops the table" if k is OpKind.DROP_TABLE else "Deletes every row of"
        add("data_loss", Severity.HIGH, f"{verb} {name}",
            f"The data cannot be recovered by reverting the migration. {size}",
            recommendation="Confirm that nothing needs the data, take a verified backup, and "
            "remove all code that uses the table before this runs.")  # fmt: skip
    if k is OpKind.DROP_COLUMN:
        add("data_loss", Severity.HIGH, f"Drops the column {name}.{op.column}",
            "Its values cannot be recovered by reverting the migration.",
            recommendation="Stop reading and writing the column in a first release, drop it "
            "in a later one (expand and contract).")  # fmt: skip
    if k in (OpKind.DATA_DELETE, OpKind.DATA_UPDATE):
        verb = "deletes" if k is OpKind.DATA_DELETE else "updates"
        every = op.has_where is False
        add("data_change", Severity.HIGH if every else Severity.MEDIUM,
            f"The migration {verb} {'every row' if every else 'rows'} of {name}",
            f"{size} The previous values are not kept by the migration.",
            recommendation="Keep a copy of the affected rows, or run large data changes in "
            "batches outside the schema migration.")  # fmt: skip

    # -- breaking names --
    if k in (OpKind.RENAME_TABLE, OpKind.RENAME_COLUMN):
        old = f"{name}.{op.column}" if k is OpKind.RENAME_COLUMN else name
        add("rename", Severity.HIGH, f"Renames {old} to {op.new_name}",
            "Code still using the old name fails as soon as the migration commits, including "
            "application instances that are still running the previous release.",
            recommendation="Add the new name, write to both, move readers, then remove the "
            "old one (expand and contract).")  # fmt: skip

    # -- types --
    if k in (OpKind.ALTER_COLUMN_TYPE, OpKind.ALTER_COLUMN) and engine != "sqlite":
        out.extend(_type_findings(a, a.old_type))

    required = op.nullable is False and op.default in (None, "null") and op.generated is None
    if k is OpKind.ADD_COLUMN and required and engine != "sqlite":
        empty = a.rows == 0
        add("not_null_without_default", Severity.MEDIUM if empty else Severity.HIGH,
            f"Adds NOT NULL column {name}.{op.column} without a default",
            f"{size} The statement fails on a table that has rows"
            + (f" ({ONLINE_DDL[engine]} instead fills them with the type's implicit default)."
               if engine in ONLINE_DDL else "."),
            recommendation="Add the column as nullable or with a default, backfill it, "
            "then make it NOT NULL.", confidence=size_confidence)  # fmt: skip
    if k is OpKind.SET_NOT_NULL or (
        k is OpKind.ALTER_COLUMN and op.nullable is False and a.old_nullable is True
    ):
        add("may_reject_existing_data", Severity.MEDIUM, f"Requires {name}.{op.column} NOT NULL",
            "The statement fails if any row holds NULL; the snapshot does not show data.",
            recommendation="Check for NULLs and backfill before this runs."
            + (" On PostgreSQL, add a CHECK (... IS NOT NULL) NOT VALID constraint and "
               "validate it first; SET NOT NULL then skips the scan."
               if engine == "postgresql" else ""))  # fmt: skip
    unique = (op.kind is OpKind.CREATE_INDEX and op.unique) or (
        op.kind is OpKind.ADD_CONSTRAINT and op.constraint in ("unique", "primary_key")
    )
    if unique:
        add("may_reject_existing_data", Severity.MEDIUM, f"Requires unique values in {name}",
            f"Fails if duplicates exist in ({', '.join(a.index_columns) or 'the columns'}).",
            recommendation="Check for duplicates before this runs.")  # fmt: skip
    if op.kind is OpKind.ADD_CONSTRAINT and op.constraint in ("foreign_key", "check"):
        add("may_reject_existing_data", Severity.MEDIUM,
            f"Adds a {op.constraint.replace('_', ' ')} to {name}",
            "Existing rows must satisfy it" + (
                " when it is validated." if op.not_valid else " or the statement fails."),
            recommendation="Check existing rows first.")  # fmt: skip

    # -- dependent database objects --
    if schema is not None and a.table is not None and k in (OpKind.DROP_TABLE, OpKind.DROP_COLUMN):
        column = op.column if k is OpKind.DROP_COLUMN else None
        refs = schema.referencing(a.table, column)
        if refs:
            add("referenced_by_foreign_key", Severity.HIGH, "Foreign keys depend on it",
                ("CASCADE also drops these constraints: " if op.cascade else
                 "The statement fails unless these are removed first: ") + ", ".join(refs),
                evidence=refs)  # fmt: skip
    if k is OpKind.DROP_COLUMN and a.table is not None:
        hit = sorted(n for n, (_, _, d) in a.table.indexes.items() if op.column in index_columns(d))
        if hit:
            add("index_removed", Severity.MEDIUM, "Indexes on the column are affected",
                f"Indexes that include it: {', '.join(hit)}.", evidence=hit)  # fmt: skip
    if k is OpKind.DROP_INDEX:
        add("index_removed", Severity.MEDIUM, f"Drops index {op.name}",
            "Queries that use it become slower. Whether any do is not known without workload "
            "data.", confidence="low",
            recommendation="Check the index's usage statistics first.")  # fmt: skip
    return out


def _type_findings(a: Analysed, old: str | None) -> list[Finding]:
    op = a.op
    before, after = parse_type(old), parse_type(op.type)
    target = f"{a.table_label}.{op.column}"
    if after is None:
        return []
    if before is None:
        return [Finding("type_change", Severity.MEDIUM, f"Changes the type of {target}",
                        "The current type is not known.", operation=a.index,
                        confidence="low")]  # fmt: skip
    change = classify_change(before, after)
    if change is TypeChange.SAME:
        return []
    evidence = [f"snapshot type: {old}", f"new type: {op.type}"]
    if change is TypeChange.WIDENING:
        return [Finding("type_widening", Severity.LOW, f"Widens the type of {target}",
                        f"{before} to {after}: existing values fit.", operation=a.index,
                        evidence=evidence)]  # fmt: skip
    narrowing = change is TypeChange.NARROWING
    return [
        Finding(
            "type_narrowing" if narrowing else "type_conversion",
            Severity.HIGH,
            f"{'Narrows' if narrowing else 'Converts'} the type of {target}",
            f"{before} to {after}: existing values may be "
            + (
                "rejected, rounded or truncated."
                if narrowing
                else "rejected or change meaning; code expecting the old type may fail."
            ),
            "Add a new column, backfill and verify it, then switch over.",
            operation=a.index,
            evidence=evidence,
        )
    ]


# Engines whose ALTER TABLE takes ALGORITHM and LOCK, and commits by itself.
ONLINE_DDL = {"mysql": "MySQL", "mariadb": "MariaDB"}


def _execution_findings(a: Analysed, engine: str, version: tuple[int, ...]) -> list[Finding]:
    """Locks, rewrites, and statements the engine would refuse."""
    op, how = a.op, a.behaviour
    out: list[Finding] = []
    if a.status in ("already_applied", "conflict") or (a.table is not None and a.table.new):
        return out
    size, confidence = _size(a)
    name = a.table_label or op.name or "?"

    def add(code: str, severity: Severity, title: str, detail: str, **kw: Any) -> None:
        out.append(Finding(code, severity, title, detail, operation=a.index, **kw))

    if engine == "sqlite" and (reason := sqlite_rejects(op, version)):
        add("unsupported_statement", Severity.HIGH, "SQLite will refuse this statement", reason)
        return out
    if op.concurrently and engine == "postgresql" and op.in_transaction is not False:
        sure = op.in_transaction is True
        add("concurrently_in_transaction", Severity.HIGH if sure else Severity.MEDIUM,
            "CONCURRENTLY cannot run inside a transaction",
            "The migration tool runs this in a transaction, so the statement fails." if sure
            else "If the migration runner uses a transaction, the statement fails.",
            recommendation="Run it outside a transaction (Alembic: "
            "op.get_context().autocommit_block()). A failed concurrent build leaves an "
            "invalid index that must be dropped.",
            confidence="high" if sure else "medium")  # fmt: skip
    if how is None:
        return out
    requested = (op.algorithm or "").upper()
    order = {"INSTANT": 0, "NOCOPY": 1, "INPLACE": 2, "COPY": 3}
    if (
        engine in ONLINE_DDL
        and requested in order
        and how.algorithm
        and order[how.algorithm] > order[requested]
    ):
        add(
            "algorithm_not_available", Severity.HIGH, f"ALGORITHM={requested} is not available",
            f"This change needs ALGORITHM={how.algorithm}; {ONLINE_DDL[engine]} rejects the "
            "statement.",
        )  # fmt: skip
    grows = how.work in ("scan", "rewrite", "index_build")
    if grows and (how.blocks_writes or how.blocks_reads):
        blocked = "reads and writes" if how.blocks_reads else "writes"
        work = {"scan": "scans", "rewrite": "rewrites", "index_build": "builds an index on"}
        advice = None
        if engine == "postgresql" and op.kind is OpKind.CREATE_INDEX:
            advice = "Use CREATE INDEX CONCURRENTLY (outside a transaction)."
        elif engine == "postgresql" and op.kind is OpKind.ADD_CONSTRAINT:
            if op.constraint in ("foreign_key", "check"):
                advice = "Add it NOT VALID, then VALIDATE CONSTRAINT in a separate step."
            else:
                advice = "Build a unique index CONCURRENTLY, then add the constraint USING it."
        elif how.work == "rewrite":
            advice = "Prefer a new column with a batched backfill, or an online schema change."
        severity = _by_size(a, Severity.HIGH if how.work == "rewrite" else Severity.MEDIUM)
        add("blocking_operation", severity, f"Blocks {blocked} on {name}",
            f"{how.lock}: the engine {work[how.work]} the table while {blocked} wait. {size} "
            "The duration is not estimated.", recommendation=advice,
            confidence=confidence)  # fmt: skip
    elif how.blocks_reads or (engine in ONLINE_DDL and how.algorithm):
        add("brief_exclusive_lock", Severity.INFO, f"Needs a brief exclusive lock on {name}",
            "The change is quick, but it waits for running transactions and new queries queue "
            "behind it.",
            recommendation="Set a lock timeout (PostgreSQL lock_timeout, MySQL and "
            "MariaDB lock_wait_timeout) and retry, and avoid long transactions while "
            "it runs.")  # fmt: skip
    if how.work == "unknown":
        add("behaviour_unknown", Severity.MEDIUM, "Lock and rewrite behaviour is not known",
            how.note or "Not enough information.", confidence="low")  # fmt: skip
    return out


def _script_findings(analysed: list[Analysed], engine: str) -> list[Finding]:
    """Findings about the script as a whole."""
    out: list[Finding] = []
    changes = [a for a in analysed if a.op.kind in _DDL and a.status not in ("already_applied",)]
    if engine in ONLINE_DDL and len(changes) > 1:
        out.append(Finding(
            "partial_failure", Severity.MEDIUM, "A failure leaves the migration half applied",
            f"{ONLINE_DDL[engine]} commits each schema change on its own; there is no "
            f"transaction to roll back {len(changes)} statements.",
            "Make each step safe to run again, or split the migration.",
        ))  # fmt: skip
    if engine == "postgresql" and len(changes) > 1:
        outside = [a for a in changes if a.op.concurrently or a.op.in_transaction is False]
        if outside:
            out.append(Finding(
                "partial_failure", Severity.MEDIUM,
                "Part of the migration runs outside a transaction",
                "If a later step fails, those steps stay applied.",
                "Put them in their own migration.",
            ))  # fmt: skip
        elif any(a.op.in_transaction is True for a in changes) and any(
            a.behaviour and a.behaviour.blocks_reads and a.table is not None for a in changes
        ):
            out.append(Finding(
                "locks_held_to_commit", Severity.MEDIUM,
                "Locks are held until the whole migration commits",
                "Locks taken by the first statement are released only after the last one.",
                "Keep slow statements in a separate migration from ones that lock busy tables.",
            ))  # fmt: skip
    return out


def analyse(
    operations: list[MigrationOperation],
    engine: str,
    version: tuple[int, ...],
    schema: Schema | None,
) -> tuple[list[Analysed], list[Finding]]:
    analysed = analyse_operations(operations, engine, version, schema)
    findings: list[Finding] = []
    for a in analysed:
        findings.extend(_operation_findings(a, engine, schema))
        findings.extend(_execution_findings(a, engine, version))
    findings.extend(_script_findings(analysed, engine))
    return analysed, findings


def checks_for(
    analysed: list[Analysed], engine: str, schema: Schema | None, snapshot_note: str | None
) -> list[dict[str, str]]:
    """What was and was not checked."""
    opaque = sum(1 for a in analysed if a.op.kind is OpKind.OPAQUE)
    if engine not in SUPPORTED_ENGINES:
        static = ("skipped", f"No migration rules for {engine}.")
    elif opaque:
        static = ("partial", f"{opaque} part(s) of the migration were not understood.")
    else:
        conditional = sum(1 for a in analysed if a.op.conditional)
        static = (
            (
                "partial",
                f"{conditional} operation(s) may not run: that depends on the code path or "
                "on the framework's version.",
            )
            if conditional
            else ("ran", f"{len(analysed)} operation(s) analysed.")
        )
    if schema is None:
        impact = ("skipped", snapshot_note or "No schema snapshot of the connection.")
    elif snapshot_note:
        impact = ("partial", snapshot_note)
    else:
        impact = ("ran", "Compared with the latest snapshot.")
    return [
        {"name": "static_analysis", "status": static[0], "reason": static[1]},
        {"name": "schema_impact", "status": impact[0], "reason": impact[1]},
    ]


def risk_level(findings: list[Finding], checks: list[dict[str, str]]) -> str:
    """The highest severity found. When nothing above 'info' was found but a check did not
    run completely, the risk is 'unknown', never 'none'."""
    ranked = [f.severity for f in findings if f.severity is not Severity.INFO]
    conclusive = all(c["status"] == "ran" for c in checks)
    if not ranked:
        return "none" if conclusive else "unknown"
    top = max(ranked, key=lambda s: SEVERITY_RANK[s])
    if not conclusive and SEVERITY_RANK[top] <= SEVERITY_RANK[Severity.LOW]:
        return "unknown"
    return top.value
