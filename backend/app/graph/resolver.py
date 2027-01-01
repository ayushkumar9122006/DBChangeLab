"""Resolve what the code names (a table, collection or key pattern) to objects in snapshots.

Resolution is by name only and is never more certain than its evidence allows:

- ``exact``: the name matches exactly one object with the same spelling, in a compatible
  database, and either the code qualifies it with the schema or the object is in the
  engine's default schema.
- ``normalized``: exactly one object matches after case folding, or only by assuming a
  schema the code does not state, or (key-value) a sampled key pattern equals the code's.
- ``ambiguous``: several objects match; each becomes a candidate, none is preferred.
- ``overlap``: (key-value only) a sampled key pattern overlaps the code's but differs.
- ``not_found``: no compatible snapshot has such an object.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from typing import Any

RELATIONAL_ENGINES = {
    "postgresql",
    "cockroachdb",
    "mysql",
    "mariadb",
    "sqlite",
    "duckdb",
    "clickhouse",
    "firebird",
    "trino",
    "presto",
    "druid",
        "pinot",
        "h2",
    "sqlserver",
}
ENGINE_FAMILY = {
    **dict.fromkeys(RELATIONAL_ENGINES, "relational"),
    "mongodb": "document",
    "couchdb": "document",
    "arangodb": "document",
    "redis": "key_value",
}
# Applications reach these with the client of the engine they are compatible with.
ENGINE_ALIASES = {
    "mariadb": "mysql",
    "tidb": "mysql",
    "cockroachdb": "postgresql",
    "postgres": "postgresql",
    "questdb": "postgresql",
    "timescaledb": "postgresql",
    "yugabytedb": "postgresql",
    "valkey": "redis",
}
# Engines whose unqualified names are looked up in a fixed default schema. For the others
# the first path element is the database the connection is bound to.
DEFAULT_SCHEMAS = {"postgresql": {"public"}, "sqlserver": {"dbo"}}
RELATION_KINDS = {"table", "view", "materialized_view", "foreign_table"}
COLLECTION_KINDS = {"collection", "view", "timeseries"}


class Match(StrEnum):
    EXACT = "exact"
    NORMALIZED = "normalized"
    AMBIGUOUS = "ambiguous"
    OVERLAP = "overlap"
    NOT_FOUND = "not_found"


@dataclass(frozen=True)
class SnapshotObject:
    snapshot_id: str
    connection_id: str
    engine: str
    key: str
    kind: str
    name: str
    path: tuple[str, ...]
    parent_key: str | None
    origin: str
    definition: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


@dataclass
class Resolution:
    match: Match
    candidates: list[SnapshotObject]
    detail: str
    searched: int = 0  # compatible snapshots searched


def family_of(engine: str) -> str:
    return ENGINE_FAMILY.get(ENGINE_ALIASES.get(engine, engine), "unknown")


def compatible(target_engine: str | None, snapshot_engine: str) -> bool:
    if not target_engine:
        return True
    norm = ENGINE_ALIASES.get(target_engine, target_engine)
    return norm == ENGINE_ALIASES.get(snapshot_engine, snapshot_engine)


def split_name(name: str) -> list[str]:
    """``"shop"."orders"`` / `shop`.`orders` / [dbo].[orders] -> ['shop', 'orders']."""
    parts = []
    for raw in name.split("."):
        part = raw.strip().strip('"`').removeprefix("[").removesuffix("]")
        if part:
            parts.append(part)
    return parts


@cache
def globs_overlap(a: str, b: str) -> bool:
    """Whether two key patterns, where ``*`` matches any run of characters, can both match
    the same key."""
    if not a:
        return not b.strip("*")
    if not b:
        return not a.strip("*")
    if a[0] == "*":
        return globs_overlap(a[1:], b) or globs_overlap(a, b[1:])
    if b[0] == "*":
        return globs_overlap(a, b[1:]) or globs_overlap(a[1:], b)
    return a[0] == b[0] and globs_overlap(a[1:], b[1:])


class Resolver:
    def __init__(self, snapshots: list[tuple[str, str, list[SnapshotObject]]]) -> None:
        """``snapshots``: (snapshot_id, engine, objects)."""
        self.engines: dict[str, str] = {sid: engine for sid, engine, _ in snapshots}
        self.relations: dict[str, list[SnapshotObject]] = {}
        self.collections: dict[str, list[SnapshotObject]] = {}
        self.key_patterns: list[SnapshotObject] = []
        self.by_key: dict[tuple[str, str], SnapshotObject] = {}
        self.children: dict[tuple[str, str], list[SnapshotObject]] = {}
        for _sid, engine, objects in snapshots:
            fam = family_of(engine)
            for obj in objects:
                self.by_key[(obj.snapshot_id, obj.key)] = obj
                if obj.parent_key:
                    self.children.setdefault((obj.snapshot_id, obj.parent_key), []).append(obj)
                if fam == "relational" and obj.kind in RELATION_KINDS:
                    self.relations.setdefault(obj.name.lower(), []).append(obj)
                elif fam == "document" and obj.kind in COLLECTION_KINDS:
                    self.collections.setdefault(obj.name.lower(), []).append(obj)
                elif fam == "key_value" and obj.kind == "key_pattern":
                    self.key_patterns.append(obj)

    def _searched(self, family: str, engine: str | None) -> int:
        return sum(
            1 for e in self.engines.values() if family_of(e) == family and compatible(engine, e)
        )

    def resolve(self, kind: str, name: str, family: str, engine: str | None) -> Resolution:
        if kind == "table" or (kind != "collection" and family == "relational"):
            return self._relation(name, engine)
        if kind == "collection" or family == "document":
            return self._collection(name, engine)
        if kind == "key_pattern" or family == "key_value":
            return self._key_pattern(name, engine)
        return Resolution(Match.NOT_FOUND, [], f"{kind} targets are not resolved to objects")

    def _relation(self, name: str, engine: str | None) -> Resolution:
        searched = self._searched("relational", engine)
        parts = split_name(name)
        if not parts:
            return Resolution(Match.NOT_FOUND, [], "empty name", searched)
        table = parts[-1]
        schema = parts[-2] if len(parts) >= 2 else None
        found = [o for o in self.relations.get(table.lower(), []) if compatible(engine, o.engine)]
        if schema is not None:
            found = [o for o in found if len(o.path) >= 2 and o.path[-2].lower() == schema.lower()]
        if not found:
            return Resolution(
                Match.NOT_FOUND, [], self._missing("relational", engine, searched), searched
            )
        exact = [
            o
            for o in found
            if o.name == table and (schema is None or (len(o.path) >= 2 and o.path[-2] == schema))
        ]
        pool = exact or found
        if schema is None and len(pool) > 1:
            in_default = [o for o in pool if self._in_default_schema(o)]
            if len(in_default) == 1:
                return Resolution(
                    Match.NORMALIZED,
                    in_default,
                    f"{len(pool)} objects are named '{table}'; the one in the default schema "
                    "was chosen, assuming the default search path",
                    searched,
                )
        if len(pool) > 1:
            return Resolution(
                Match.AMBIGUOUS,
                pool,
                f"{len(pool)} objects in the project's snapshots match '{name}'",
                searched,
            )
        obj = pool[0]
        if exact and (schema is not None or self._in_default_schema(obj)):
            return Resolution(Match.EXACT, pool, "the name matches exactly one object", searched)
        if not exact:
            detail = "matched without regard to letter case"
        else:
            detail = f"matched in schema '{obj.path[-2]}', which the code does not name"
        return Resolution(Match.NORMALIZED, pool, detail, searched)

    def _in_default_schema(self, obj: SnapshotObject) -> bool:
        engine = ENGINE_ALIASES.get(obj.engine, obj.engine)
        defaults = DEFAULT_SCHEMAS.get(engine)
        if defaults is None:
            return True
        return len(obj.path) >= 2 and obj.path[-2] in defaults

    def _collection(self, name: str, engine: str | None) -> Resolution:
        searched = self._searched("document", engine)
        found = [o for o in self.collections.get(name.lower(), []) if compatible(engine, o.engine)]
        if not found and "." in name:  # "db.collection"
            db, _, coll = name.partition(".")
            found = [
                o
                for o in self.collections.get(coll.lower(), [])
                if compatible(engine, o.engine) and o.path and o.path[0] == db
            ]
        if not found:
            return Resolution(
                Match.NOT_FOUND, [], self._missing("document", engine, searched), searched
            )
        exact = [o for o in found if o.name == name or ".".join(o.path) == name]
        pool = exact or found
        if len(pool) > 1:
            return Resolution(
                Match.AMBIGUOUS,
                pool,
                f"{len(pool)} collections in the project's snapshots are named '{name}'",
                searched,
            )
        if exact:
            return Resolution(
                Match.EXACT, pool, "the name matches exactly one collection", searched
            )
        return Resolution(Match.NORMALIZED, pool, "matched without regard to letter case", searched)

    def _key_pattern(self, pattern: str, engine: str | None) -> Resolution:
        searched = self._searched("key_value", engine)
        pool = [o for o in self.key_patterns if compatible(engine, o.engine)]
        equal = [o for o in pool if o.name == pattern]
        if equal:
            return Resolution(
                Match.NORMALIZED if len(equal) == 1 else Match.AMBIGUOUS,
                equal,
                "a key pattern sampled from the database equals the pattern in the code "
                "(sampled patterns are inferred, not catalog metadata)",
                searched,
            )
        overlapping = [o for o in pool if globs_overlap(o.name, pattern)]
        if overlapping:
            return Resolution(
                Match.OVERLAP,
                overlapping,
                "sampled key pattern(s) overlap the pattern in the code but are not equal",
                searched,
            )
        detail = self._missing("key_value", engine, searched)
        if searched:
            detail += "; key patterns come from sampling, so matching keys may not have existed"
        return Resolution(Match.NOT_FOUND, [], detail, searched)

    @staticmethod
    def _missing(family: str, engine: str | None, searched: int) -> str:
        what = f"{engine} " if engine else ""
        if not searched:
            return f"no snapshot of a {what}{family.replace('_', '-')} database in the project"
        return f"not found in {searched} {what}snapshot(s) of the project"

    def child(self, parent: SnapshotObject, kind: str, name: str) -> SnapshotObject | None:
        """A column (or document field) of a table (or collection), by name; exact spelling
        first, then case-insensitively if that is unambiguous."""
        kids = [
            o for o in self.children.get((parent.snapshot_id, parent.key), []) if o.kind == kind
        ]
        exact = [o for o in kids if o.name == name]
        if exact:
            return exact[0]
        folded = [o for o in kids if o.name.lower() == name.lower()]
        return folded[0] if len(folded) == 1 else None
