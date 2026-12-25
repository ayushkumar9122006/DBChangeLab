"""Shared state and helpers for detectors working on one file."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from dbchangelab_analysis import sql as sqlmod
from dbchangelab_analysis.libraries import Library
from dbchangelab_analysis.model import (
    Certainty,
    Component,
    ComponentKind,
    Dependency,
    Fact,
    Family,
    Location,
    MigrationFile,
    Operation,
    Target,
    TargetKind,
)
from dbchangelab_analysis.parsing import Locatable, StringValue, line_of


def short_hash(*parts: object) -> str:
    return hashlib.sha1(
        "\x1f".join(str(p) for p in parts).encode(), usedforsecurity=False
    ).hexdigest()[:16]


@dataclass(frozen=True)
class Export:
    """A module-level name another file can import: a database client or collection handle.

    Roles: redis, mongo_client, mongo_db, mongo_collection (``value`` = collection name),
    prisma, sql, sqltag, knex, sequelize, typeorm, drizzle.
    """

    role: str
    package: str
    engine: str | None = None
    value: str | None = None
    symbol: str = ""  # the full name of a Ruby model


@dataclass(frozen=True)
class CallSite:
    """A call recorded during detection, resolved to its callee after all files are read.

    ``ref`` forms: ("name", n) a plain call; ("member", owner, n) ``self.n()``/``this.n()``
    inside ``owner``; ("module", local, n) ``mod.n()`` on a locally imported module or class;
    ("task", name) a job by registered name; ("queue", name, framework) a job queue.
    """

    kind: str  # "calls" or "enqueues"
    ref: tuple[str, ...]
    caller: str | None
    location: Location
    offset: int


@dataclass
class FileContext:
    path: str
    language: str
    source: bytes
    # Libraries imported by this file: local name -> (package, Library)
    imports: dict[str, tuple[str, Library]] = field(default_factory=dict)
    packages: set[str] = field(default_factory=set)
    components: list[Component] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    dependencies: list[Dependency] = field(default_factory=list)
    migrations: list[MigrationFile] = field(default_factory=list)
    # Model references to resolve across files: fact id -> (framework, model name, strict)
    model_refs: dict[str, tuple[str, str, bool]] = field(default_factory=dict)
    # Names in a model reference that may be relations to other models (fact id -> names);
    # checked against the model's definition after all files are scanned.
    relation_refs: dict[str, list[str]] = field(default_factory=dict)
    # Things the scan report should mention about this file (limits hit, partial results).
    notes: list[str] = field(default_factory=list)
    # Cross-file resolution: names this file imports from local modules
    # (local name -> (module as written, imported name)), names it offers to other files,
    # and, on a second pass, the clients its imports resolved to.
    local_imports: dict[str, tuple[str, str]] = field(default_factory=dict)
    exports: dict[str, Export] = field(default_factory=dict)
    seeds: dict[str, Export] = field(default_factory=dict)
    # Functions defined in the file (dotted symbol -> location), class symbols, and calls.
    definitions: dict[str, Location] = field(default_factory=dict)
    classes: set[str] = field(default_factory=set)
    call_sites: list[CallSite] = field(default_factory=list)
    # Languages whose files are not named after what they hold (Kotlin, C#, Ruby, PHP):
    # the package or namespace of the file, the interfaces among its classes, and the direct
    # supertypes of each class. See scanner.ClassIndex.
    namespace: str = ""
    interfaces: set[str] = field(default_factory=set)
    supertypes: dict[str, list[str]] = field(default_factory=dict)

    # -- engine hints -------------------------------------------------------------------
    def engine_for(self, family: Family) -> str | None:
        """The engine of the file's only driver of ``family``, if that is unambiguous.

        Not when the file also imports an engine-agnostic layer of the same family (an ORM
        or query builder such as SQLAlchemy or Prisma): its statements may run through
        that layer on another engine, so a driver import alone does not identify it.
        """
        libs = [lib for _, lib in self.imports.values() if lib.family == family]
        if any(lib.engine is None for lib in libs):
            return None
        engines = {lib.engine for lib in libs if lib.engine}
        return engines.pop() if len(engines) == 1 else None

    def seed_packages(self) -> None:
        """Count libraries behind imported clients as used (without a dependency record)."""
        for export in self.seeds.values():
            self.packages.add(export.package)

    def uses(self, *packages: str) -> bool:
        return any(p in self.packages for p in packages)

    # -- locations ----------------------------------------------------------------------
    def location(self, node: Locatable, symbol: str | None) -> Location:
        line, end_line, column = line_of(node)
        return Location(path=self.path, line=line, end_line=end_line, column=column, symbol=symbol)

    # -- recording ----------------------------------------------------------------------
    def define(self, symbol: str, node: Locatable) -> None:
        self.definitions.setdefault(symbol, self.location(node, symbol))

    def call_site(
        self, kind: str, ref: tuple[str, ...], caller: str | None, node: Locatable
    ) -> None:
        self.call_sites.append(
            CallSite(kind, ref, caller, self.location(node, caller), node.start_byte)
        )

    def component(
        self,
        kind: ComponentKind,
        name: str,
        node: Locatable,
        framework: str,
        symbol: str | None,
        body: Locatable | None = None,
        certainty: Certainty = Certainty.EXACT,
        **attributes: object,
    ) -> Component:
        span_node = body or node
        comp = Component(
            id=short_hash(kind.value, self.path, name, node.start_byte),
            kind=kind,
            name=name,
            language=self.language,
            framework=framework,
            location=self.location(node, symbol),
            certainty=certainty,
            attributes={k: v for k, v in attributes.items() if v is not None},
            span=(span_node.start_byte, span_node.end_byte),
        )
        self.components.append(comp)
        return comp

    def fact(
        self,
        detector: str,
        node: Locatable,
        symbol: str | None,
        target: Target,
        operation: Operation,
        certainty: Certainty,
        reason: str,
        query: str | None = None,
        dialect: str | None = None,
    ) -> Fact:
        fact = Fact(
            id=short_hash(
                detector, self.path, node.start_byte, target.kind, target.name, operation
            ),
            detector=detector,
            target=target,
            operation=operation,
            certainty=certainty,
            reason=reason,
            location=self.location(node, symbol),
            query=sqlmod.clip(query) if query else None,
            query_sha256=sqlmod.digest(query) if query else None,
            dialect=dialect,
            offset=node.start_byte,
        )
        if all(f.id != fact.id for f in self.facts):
            self.facts.append(fact)
        return fact

    def model_fact(
        self,
        detector: str,
        node: Locatable,
        symbol: str | None,
        framework: str,
        model: str,
        operation: Operation,
        reason: str,
        family: Family,
        strict: bool,
        fields: list[str] | None = None,
        relations: list[str] | None = None,
    ) -> None:
        """A use of an ORM model by name; resolved to a table/collection after all files.

        ``strict`` references are kept (as uncertain) even if the model is not found;
        heuristic ones (e.g. ``X.objects.filter``) are dropped when unresolved.
        """
        fact = self.fact(
            detector,
            node,
            symbol,
            Target(kind=TargetKind.MODEL, name=model, family=family, fields=fields or []),
            operation,
            Certainty.INFERRED,
            reason,
        )
        self.model_refs[fact.id] = (framework, model, strict)
        if relations:
            self.relation_refs[fact.id] = relations

    def sql_facts(
        self,
        detector: str,
        node: Locatable,
        symbol: str | None,
        value: StringValue,
        how: str,
        engine: str | None = None,
    ) -> int:
        """Facts for every table a SQL string refers to. Returns how many were recorded."""
        engine = engine or self.engine_for(Family.RELATIONAL)
        analysis = sqlmod.analyze(value.value, engine)
        dialect = sqlmod.DIALECTS.get(engine or "")
        if not analysis.parsed:
            self.fact(
                detector, node, symbol,
                Target(kind=TargetKind.TABLE, name="(unparsed SQL)", family=Family.RELATIONAL, engine=engine),
                Operation.UNKNOWN, Certainty.UNCERTAIN,
                f"{how}; the SQL could not be parsed: {analysis.error}", value.value, dialect,
            )  # fmt: skip
            return 1
        if value.dynamic and not value.parameterised:
            certainty = Certainty.INFERRED
            reason = f"{how}; the query is built at runtime, these tables are in its static text"
        else:
            certainty = Certainty.EXACT
            reason = f"{how}; literal SQL" + (
                " with bind parameters" if value.parameterised else ""
            )
        count = 0
        for table in analysis.tables:
            self.fact(
                detector, node, symbol,
                Target(kind=TargetKind.TABLE, name=table.name, family=Family.RELATIONAL,
                       engine=engine, fields=table.fields),
                table.operation, certainty, reason, value.value, dialect,
            )  # fmt: skip
            count += 1
        if analysis.dynamic_table:
            self.fact(
                detector, node, symbol,
                Target(kind=TargetKind.TABLE, name="(dynamic table name)", family=Family.RELATIONAL, engine=engine),
                Operation.UNKNOWN, Certainty.UNCERTAIN,
                f"{how}; a table name is interpolated at runtime and cannot be determined statically",
                value.value, dialect,
            )  # fmt: skip
            count += 1
        return count
