"""Results of a source scan: files, components, database-access facts and their evidence.

Every fact carries a ``certainty``:

- ``exact``: the source states it literally (a literal query naming a table, an ORM class
  declaring its table, a literal collection name).
- ``inferred``: derived through a convention or a resolution step (a framework's default table
  name, an ORM class referenced from another file, a key pattern built from a format string).
- ``uncertain``: the code builds the target at runtime (string concatenation, interpolated
  identifiers, unresolved symbols). Shown, never treated as confirmed.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from dbchangelab_analysis.migrations.model import MigrationOperation


class Certainty(StrEnum):
    EXACT = "exact"
    INFERRED = "inferred"
    UNCERTAIN = "uncertain"


CERTAINTY_RANK = {Certainty.EXACT: 3, Certainty.INFERRED: 2, Certainty.UNCERTAIN: 1}


def weakest(*values: Certainty) -> Certainty:
    return min(values, key=lambda c: CERTAINTY_RANK[c])


class Operation(StrEnum):
    READ = "read"
    WRITE = "write"
    DELETE = "delete"
    DDL = "ddl"
    MAPS = "maps"  # an ORM model / schema definition maps onto the target
    UNKNOWN = "unknown"


class TargetKind(StrEnum):
    TABLE = "table"
    COLLECTION = "collection"
    KEY_PATTERN = "key_pattern"
    MODEL = "model"  # an ORM model not (yet) resolved to a table or collection


class Family(StrEnum):
    RELATIONAL = "relational"
    DOCUMENT = "document"
    KEY_VALUE = "key_value"
    UNKNOWN = "unknown"


class ComponentKind(StrEnum):
    ENDPOINT = "endpoint"
    JOB = "job"
    ORM_MODEL = "orm_model"
    CONNECTION = "connection"  # a database client or connection definition
    MIGRATION = "migration"


class Location(BaseModel):
    path: str = Field(description="Path relative to the repository root, '/'-separated")
    line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    column: int = Field(0, ge=0)
    symbol: str | None = Field(None, description="Enclosing class/function, dotted")


class Target(BaseModel):
    kind: TargetKind
    name: str = Field(description="Object name as written (may include a schema prefix)")
    family: Family = Family.UNKNOWN
    engine: str | None = Field(None, description="Engine hint from imports or configuration")
    fields: list[str] = Field(default_factory=list)


class Component(BaseModel):
    """A part of the application: an endpoint, a background job, an ORM model, ..."""

    id: str
    kind: ComponentKind
    name: str
    language: str
    framework: str
    location: Location
    certainty: Certainty = Certainty.EXACT
    attributes: dict[str, Any] = Field(default_factory=dict)
    # Byte range of the component's body in its file, used to attach facts to it.
    span: tuple[int, int] = Field((0, 0), exclude=True)


class Fact(BaseModel):
    """One piece of evidence that code accesses (or maps onto) a database object."""

    id: str
    detector: str
    target: Target
    operation: Operation
    certainty: Certainty
    reason: str
    location: Location
    component_id: str | None = None
    query: str | None = Field(None, description="Query text, clipped and redacted")
    query_sha256: str | None = None
    dialect: str | None = None
    # Byte offset in the file, used to attach the fact to the innermost component.
    offset: int = Field(0, exclude=True)


class CallKind(StrEnum):
    CALLS = "calls"  # a function or component calls a function defined in the scanned code
    ENQUEUES = "enqueues"  # code hands work to a background job (Celery .delay, BullMQ add)


class CodeRef(BaseModel):
    """A function or component in the scanned code."""

    path: str
    symbol: str | None = Field(
        None, description="Dotted function name; None for a component without one"
    )
    component_id: str | None = None


class CallRelation(BaseModel):
    """A static call from one piece of code to another, both in the scanned repository.

    Resolved by name only (same file, an enclosing scope, ``self``/``this`` methods, or one
    level of local import), so always ``inferred``: dynamic dispatch, shadowing and calls
    through instances are not followed.
    """

    id: str
    kind: CallKind
    caller: CodeRef
    callee: CodeRef
    location: Location
    certainty: Certainty = Certainty.INFERRED
    reason: str


class Dependency(BaseModel):
    """A database driver, ORM or framework the code uses."""

    name: str
    ecosystem: str = Field(description="pypi, npm, maven, go, nuget, rubygems or packagist")
    category: str = Field(description="driver, orm, web_framework, job_framework")
    engine: str | None = None
    family: Family = Family.UNKNOWN
    version: str | None = Field(None, description="Version constraint as declared")
    source: str = Field(description="'manifest' or 'import'")
    location: Location


class MigrationFile(BaseModel):
    path: str
    tool: str
    version: str | None = None
    language: str
    revision: str | None = None
    parents: list[str] = Field(default_factory=list)
    direction: str = "up"
    operations: list[MigrationOperation] | None = Field(
        None, description="None when this migration format is not analysed"
    )


class FileStatus(StrEnum):
    ANALYZED = "analyzed"
    PARSE_ERRORS = "parse_errors"  # analysed, but the parser recovered from syntax errors
    NOT_ANALYZED = "not_analyzed"  # language counted but no analyser exists
    SKIPPED_LARGE = "skipped_large"
    SKIPPED_BINARY = "skipped_binary"
    SKIPPED_SENSITIVE = "skipped_sensitive"
    SKIPPED_GENERATED = "skipped_generated"  # minified bundles, designer files
    FAILED = "failed"  # a detector raised; reported as a diagnostic, never silently dropped


class FileRecord(BaseModel):
    path: str
    language: str
    size: int
    sha256: str | None = None
    status: FileStatus
    error_nodes: int = 0


class Diagnostic(BaseModel):
    path: str | None
    level: str = Field(description="info or warning")
    message: str


class ScanResult(BaseModel):
    analyzer_version: str
    detectors: dict[str, str] = Field(description="Detector id -> version")
    complete: bool = True
    duration_ms: float = 0
    languages: dict[str, int] = Field(default_factory=dict, description="Files per language")
    files: list[FileRecord] = Field(default_factory=list)
    components: list[Component] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    calls: list[CallRelation] = Field(default_factory=list)
    dependencies: list[Dependency] = Field(default_factory=list)
    migrations: list[MigrationFile] = Field(default_factory=list)
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    def stats(self) -> dict[str, Any]:
        by_certainty: dict[str, int] = {}
        for f in self.facts:
            by_certainty[f.certainty.value] = by_certainty.get(f.certainty.value, 0) + 1
        by_kind: dict[str, int] = {}
        for c in self.components:
            by_kind[c.kind.value] = by_kind.get(c.kind.value, 0) + 1
        return {
            "files": len(self.files),
            "analyzed_files": sum(
                1 for f in self.files if f.status in (FileStatus.ANALYZED, FileStatus.PARSE_ERRORS)
            ),
            "facts": len(self.facts),
            "facts_by_certainty": by_certainty,
            "components": by_kind,
            "calls": len(self.calls),
            "dependencies": len(self.dependencies),
            "migrations": len(self.migrations),
        }
