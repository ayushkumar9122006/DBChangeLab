"""A snapshot as a schema that a migration's operations can be applied to, in order."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from dbchangelab_analysis.migrations import MigrationOperation, OpKind

from app.graph.resolver import RELATION_KINDS, SnapshotObject, split_name

CONSTRAINT_KINDS = {
    "primary_key", "unique_constraint", "foreign_key", "check_constraint", "exclusion_constraint",
}  # fmt: skip


@dataclass
class Column:
    name: str
    type: str | None
    nullable: bool | None
    key: str | None = None  # snapshot object key
    collation: str | None = None


@dataclass
class Table:
    name: str
    schema: str | None
    key: str | None = None  # None: created by this migration
    kind: str = "table"
    rows: int | None = None  # the engine's estimate at snapshot time; None: unknown
    bytes: int | None = None
    columns: dict[str, Column] = field(default_factory=dict)
    # name -> (snapshot key, kind, definition)
    indexes: dict[str, tuple[str | None, str, dict[str, Any]]] = field(default_factory=dict)
    constraints: dict[str, tuple[str | None, str, dict[str, Any]]] = field(default_factory=dict)

    @property
    def new(self) -> bool:
        return self.key is None

    @property
    def qualified(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name


def index_columns(definition: dict[str, Any]) -> list[str]:
    found = []
    for item in definition.get("columns") or definition.get("parts") or []:
        name = item.get("column") if isinstance(item, dict) else item
        if isinstance(name, str):
            found.append(name.strip('"`'))
    return found


def _statistic(statistics: dict[str, Any], name: str) -> int | None:
    value = statistics.get(name)
    return int(value) if isinstance(value, (int, float)) and value >= 0 else None


class Schema:
    def __init__(
        self, engine: str, objects: list[SnapshotObject], statistics: dict[str, dict[str, Any]]
    ) -> None:
        self.engine = engine
        self.tables: dict[str, list[Table]] = {}  # lower-case name -> tables
        by_key: dict[str, Table] = {}
        for o in objects:
            if o.kind in RELATION_KINDS:
                stats = statistics.get(o.key, {})
                table = Table(
                    o.name, o.path[-2] if len(o.path) >= 2 else None, o.key, o.kind,
                    rows=_statistic(stats, "estimated_rows"),
                    bytes=_statistic(stats, "total_bytes"),
                )  # fmt: skip
                by_key[o.key] = table
                self.tables.setdefault(o.name.lower(), []).append(table)
        for o in objects:
            parent = by_key.get(o.parent_key or "")
            if parent is None:
                continue
            d = o.definition
            if o.kind == "column":
                parent.columns[o.name.lower()] = Column(
                    o.name, d.get("data_type") or d.get("declared_type"), d.get("nullable"), o.key,
                    d.get("collation"),
                )  # fmt: skip
            elif o.kind == "index":
                parent.indexes[o.name.lower()] = (o.key, o.kind, d)
            elif o.kind in CONSTRAINT_KINDS:
                parent.constraints[o.name.lower()] = (o.key, o.kind, d)

    def table(self, name: str | None) -> Table | None:
        """The one table the name refers to; None when missing or ambiguous."""
        parts = split_name(name or "")
        if not parts:
            return None
        found = self.tables.get(parts[-1].lower(), [])
        if len(parts) >= 2:
            found = [t for t in found if (t.schema or "").lower() == parts[-2].lower()]
        if len(found) > 1:
            found = [t for t in found if t.schema == "public"]
        return found[0] if len(found) == 1 else None

    def index_owner(self, name: str) -> Table | None:
        leaf = split_name(name)[-1].lower() if name else ""
        owners = [t for group in self.tables.values() for t in group if leaf in t.indexes]
        return owners[0] if len(owners) == 1 else None

    def referencing(self, table: Table, column: str | None = None) -> list[str]:
        """Foreign keys of other tables that point at the table (or one of its columns)."""
        found = []
        for group in self.tables.values():
            for other in group:
                for name, (_, kind, d) in other.constraints.items():
                    ref = d.get("references") or {}
                    if kind != "foreign_key" or other is table:
                        continue
                    if str(ref.get("table", "")).lower() != table.name.lower():
                        continue
                    if column is None or column in (ref.get("columns") or []):
                        found.append(f"{other.qualified}.{name}")
        return sorted(found)

    def apply(self, op: MigrationOperation, table: Table | None) -> None:
        """Make the operation's effect visible to the operations after it."""
        k = op.kind
        if k is OpKind.CREATE_TABLE and op.table:
            parts = split_name(op.table)
            new = Table(parts[-1], parts[-2] if len(parts) >= 2 else None, rows=0)
            new.columns = {c.lower(): Column(c, None, None) for c in op.columns}
            self.tables.setdefault(new.name.lower(), []).append(new)
            return
        if k is OpKind.ALTER_OBJECT and op.object_type == "index" and op.name and op.new_name:
            leaf = split_name(op.name)[-1].lower()
            owner = table if table and leaf in table.indexes else self.index_owner(op.name)
            if owner is not None:
                index = owner.indexes.pop(leaf)
                owner.indexes[op.new_name.lower()] = index
            return
        if table is None:
            return
        column = (op.column or "").lower()
        if k is OpKind.DROP_TABLE:
            self.tables[table.name.lower()].remove(table)
        elif k is OpKind.RENAME_TABLE and op.new_name:
            self.tables[table.name.lower()].remove(table)
            table.name = split_name(op.new_name)[-1]
            self.tables.setdefault(table.name.lower(), []).append(table)
        elif k is OpKind.TRUNCATE_TABLE:
            table.rows = 0
        elif k is OpKind.ADD_COLUMN and op.column:
            table.columns[column] = Column(op.column, op.type, op.nullable)
        elif k is OpKind.DROP_COLUMN:
            table.columns.pop(column, None)
        elif k is OpKind.RENAME_COLUMN and op.new_name and column in table.columns:
            old = table.columns.pop(column)
            old.name = op.new_name
            table.columns[op.new_name.lower()] = old
        elif column in table.columns:
            current = table.columns[column]
            current.type = op.type or current.type
            current.nullable = current.nullable if op.nullable is None else op.nullable
        elif k is OpKind.CREATE_INDEX and op.name:
            table.indexes[op.name.lower()] = (
                None, "index", {"columns": op.columns, "unique": op.unique},
            )  # fmt: skip
        elif k is OpKind.DROP_INDEX and op.name:
            table.indexes.pop(split_name(op.name)[-1].lower(), None)
        elif k is OpKind.ADD_CONSTRAINT and op.name:
            table.constraints[op.name.lower()] = (
                None, f"{op.constraint}", {"columns": op.columns},
            )  # fmt: skip
        elif k is OpKind.DROP_CONSTRAINT and op.name:
            table.constraints.pop(op.name.lower(), None)
