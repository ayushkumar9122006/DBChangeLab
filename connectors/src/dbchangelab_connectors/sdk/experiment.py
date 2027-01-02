"""Before-and-after experiments on a disposable copy of a database.

The only write path in the SDK. An engine provides a ``Sandbox`` (a copy it created and will
delete); the source database is only read. Statements are limited to an allow-list before
anything runs. Timings are client-side, single-connection measurements on a small copy, not a
prediction of production behaviour.
"""

from __future__ import annotations

import math
import re
import statistics
import time
from collections.abc import Callable
from typing import Any, Literal, Protocol

import sqlglot
from pydantic import BaseModel, Field, field_validator
from sqlglot import expressions as exp
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import TokenType

from .errors import AdapterError
from .generate import MAX_GENERATED_ROWS, CannotGenerate, GenerateRows, insert_statements
from .workload import PlanReport, check_explainable

MAX_STATEMENTS = 20
MAX_QUERIES = 20
MAX_ROWS_FETCHED = 10000
FACTOR = 1.5
MIN_DELTA_MS = 1.0
SANDBOX_NAME = re.compile(r"^dbcl_exp_[a-f0-9]{32}$")
_FORBIDDEN_FUNCTIONS = ("pg_", "dblink", "lo_", "set_config", "load_extension", "readfile",
                        "writefile", "query_to_xml", "load_file", "get_lock")  # fmt: skip

_CREATE_KINDS = {"TABLE", "INDEX", "VIEW", "SEQUENCE"}


class ExperimentRefused(AdapterError):
    """The experiment cannot be conducted safely. Nothing was changed."""

    category = "experiment_refused"


class ExperimentCancelled(AdapterError):
    category = "cancelled"


class ExperimentSpec(BaseModel):
    change: str = Field(min_length=1, max_length=20000)
    queries: list[str] = Field(min_length=1, max_length=MAX_QUERIES)
    iterations: int = Field(20, ge=5, le=200)
    generate: list[GenerateRows] = Field(
        default_factory=list,
        max_length=5,
        description="Made-up rows added to tables of the copy before anything is measured.",
    )

    @field_validator("generate")
    @classmethod
    def _total(cls, value: list[GenerateRows]) -> list[GenerateRows]:
        if sum(g.rows for g in value) > MAX_GENERATED_ROWS:
            raise ValueError(f"at most {MAX_GENERATED_ROWS} rows can be generated")
        return value


class QueryMeasure(BaseModel):
    runs: int = 0
    rows: int | None = None
    min_ms: float | None = None
    p50_ms: float | None = None
    p95_ms: float | None = None
    mean_ms: float | None = None
    plan: PlanReport | None = None
    error: str | None = None


class StepResult(BaseModel):
    statement: str
    duration_ms: float | None = None
    error: str | None = None


QueryOutcome = Literal["faster", "slower", "similar", "broke", "error_before", "not_measured"]
Outcome = Literal[
    "change_failed", "queries_broke", "slower", "faster", "no_difference_observed", "inconclusive"
]


class Comparison(BaseModel):
    query: str
    outcome: QueryOutcome
    before: QueryMeasure
    after: QueryMeasure | None
    rows_changed: bool = False


class ExperimentResult(BaseModel):
    isolation: str
    engine: str
    version: str
    outcome: Outcome
    steps: list[StepResult]
    queries: list[Comparison]
    size_before_bytes: int | None = None
    size_after_bytes: int | None = None
    notes: list[str] = []
    cleaned: bool = False


class Sandbox(Protocol):
    isolation: str
    engine: str
    version: str
    dialect: str

    def execute(self, statement: str) -> None: ...
    def run_query(self, sql: str) -> int:
        """Run a read-only query, fetch its rows and return how many."""

    def explain(self, sql: str) -> PlanReport: ...
    def size_bytes(self) -> int | None: ...
    def analyze(self) -> None: ...
    def destroy(self) -> bool:
        """Delete the copy. False when it could not be deleted."""


Monitor = Callable[[str, float], None]  # raises ExperimentCancelled to stop


def split_statements(sql: str, dialect: str) -> list[str]:
    """Split on top-level semicolons, keeping the original text of each statement."""
    try:
        tokens = sqlglot.tokenize(sql, read=dialect)
    except SqlglotError as exc:
        raise ExperimentRefused("the statements could not be read") from exc
    parts, start = [], 0
    for token in tokens:
        if token.token_type == TokenType.SEMICOLON:
            parts.append(sql[start : token.start])
            start = token.end + 1
    parts.append(sql[start:])
    return [p.strip() for p in parts if sqlglot.tokenize(p, read=dialect)]


def _forbidden(node: exp.Expr, dialect: str) -> str | None:
    if isinstance(node, exp.Command):
        return "it uses syntax that cannot be checked"
    if isinstance(node, exp.Func):
        name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
        if name.startswith(_FORBIDDEN_FUNCTIONS):
            return f"function {name} is not allowed"
    if isinstance(node, exp.Table):
        if node.catalog:
            return "references to another database are not allowed"
        if node.db.lower() in ("pg_catalog", "information_schema"):
            return "system catalogs cannot be used"
        if node.db and dialect == "mysql":
            # It would name the real database instead of the copy.
            return "table names must not include the database"
    return None


def _check_comments(text: str, dialect: str) -> None:
    if dialect == "mysql" and (
        "/*!" in text or "/*m!" in text.lower()
    ):  # MySQL runs what is inside
        raise ExperimentRefused("executable comments (/*! ... */) are not allowed")


def check_statement(statement: str, dialect: str) -> None:
    _check_comments(statement, dialect)
    try:
        parsed = [s for s in sqlglot.parse(statement, read=dialect) if s is not None]
    except (SqlglotError, RecursionError) as exc:
        raise ExperimentRefused(f"statement could not be parsed: {statement[:80]}") from exc
    if len(parsed) != 1:
        raise ExperimentRefused("each statement must be a single statement")
    tree = parsed[0]
    allowed = isinstance(
        tree, exp.Insert | exp.Update | exp.Delete | exp.TruncateTable | exp.Comment
    ) or (
        isinstance(tree, exp.Create | exp.Drop | exp.Alter)
        and str(tree.args.get("kind", "")).upper() in _CREATE_KINDS
    )
    if not allowed:
        raise ExperimentRefused(
            "only table, column, index, view, sequence and data statements are accepted: "
            f"{statement[:80]}"
        )
    for node in tree.walk():
        problem = _forbidden(node, dialect)
        if problem:
            raise ExperimentRefused(f"statement refused, {problem}: {statement[:80]}")


def validate(spec: ExperimentSpec, dialect: str) -> tuple[list[str], list[str]]:
    """The statements and queries that may run, or ``ExperimentRefused``."""
    statements = split_statements(spec.change, dialect)
    if not 1 <= len(statements) <= MAX_STATEMENTS:
        raise ExperimentRefused(f"between 1 and {MAX_STATEMENTS} statements are accepted")
    for statement in statements:
        check_statement(statement, dialect)
    queries = []
    for query in spec.queries:
        _check_comments(query, dialect)
        try:
            text = check_explainable(query, dialect)
        except (AdapterError, SqlglotError) as exc:
            raise ExperimentRefused(f"workload queries must each be one SELECT: {exc}") from exc
        for node in sqlglot.parse_one(text, read=dialect).walk():
            problem = _forbidden(node, dialect)
            if problem:
                raise ExperimentRefused(f"query refused, {problem}: {query[:80]}")
        queries.append(text)
    return statements, queries


def _percentile(ordered: list[float], fraction: float) -> float:
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _message(exc: AdapterError) -> str:
    return f"{exc.category}: {exc.message}"[:500]


def _measure(
    sandbox: Sandbox, query: str, iterations: int, monitor: Monitor, at: float
) -> QueryMeasure:
    try:
        plan = sandbox.explain(query)
        sandbox.run_query(query)  # warm-up, not measured
        times, rows = [], 0
        for _ in range(iterations):
            monitor("Measuring", at)
            start = time.perf_counter()
            rows = sandbox.run_query(query)
            times.append((time.perf_counter() - start) * 1000)
    except ExperimentCancelled:
        raise
    except AdapterError as exc:
        return QueryMeasure(error=_message(exc))
    times.sort()
    return QueryMeasure(
        runs=len(times), rows=rows, plan=plan, min_ms=times[0], p50_ms=_percentile(times, 0.5),
        p95_ms=_percentile(times, 0.95), mean_ms=statistics.fmean(times),
    )  # fmt: skip


def compare_query(query: str, before: QueryMeasure, after: QueryMeasure | None) -> Comparison:
    outcome: QueryOutcome
    changed = False
    if before.error:
        outcome = "error_before"
    elif after is None:
        outcome = "not_measured"
    elif after.error or before.p50_ms is None or after.p50_ms is None:
        outcome = "broke"
    else:
        changed = before.rows != after.rows
        delta = after.p50_ms - before.p50_ms
        if after.p50_ms >= before.p50_ms * FACTOR and delta >= MIN_DELTA_MS:
            outcome = "slower"
        elif before.p50_ms >= after.p50_ms * FACTOR and -delta >= MIN_DELTA_MS:
            outcome = "faster"
        else:
            outcome = "similar"
    return Comparison(
        query=query, outcome=outcome, before=before, after=after, rows_changed=changed
    )


def overall(steps: list[StepResult], queries: list[Comparison]) -> Outcome:
    found = {q.outcome for q in queries}
    if any(s.error for s in steps):
        return "change_failed"
    if "broke" in found:
        return "queries_broke"
    if "slower" in found:
        return "slower"
    if "error_before" in found:
        return "inconclusive"  # a query that never ran proves nothing
    return "faster" if "faster" in found else "no_difference_observed"


def conduct(
    sandbox: Sandbox, statements: list[str], queries: list[str], iterations: int,
    monitor: Monitor, generate: list[GenerateRows] | None = None,
) -> ExperimentResult:  # fmt: skip
    """Baseline, change, measure again. The caller creates and destroys the sandbox."""
    for request in generate or []:
        monitor("Generating rows", 0.15)
        try:
            for statement in insert_statements(sandbox, request):  # type: ignore[arg-type]
                sandbox.execute(statement)
        except (CannotGenerate, AdapterError) as exc:
            reason = exc.message if isinstance(exc, AdapterError) else str(exc)
            raise ExperimentRefused(
                f"rows could not be generated for {request.table}: {reason}"[:500]
            ) from None
    sandbox.analyze()
    size_before = sandbox.size_bytes()
    before = [
        _measure(sandbox, q, iterations, monitor, 0.2 + 0.3 * i / len(queries))
        for i, q in enumerate(queries)
    ]
    steps: list[StepResult] = []
    for statement in statements:
        monitor("Applying the change", 0.55)
        start = time.perf_counter()
        try:
            sandbox.execute(statement)
        except ExperimentCancelled:
            raise
        except AdapterError as exc:
            steps.append(StepResult(statement=statement, error=_message(exc)))
            break
        steps.append(
            StepResult(statement=statement, duration_ms=(time.perf_counter() - start) * 1000)
        )
    failed = any(s.error for s in steps)
    after: list[QueryMeasure | None] = [None] * len(queries)
    size_after = None
    if not failed:
        sandbox.analyze()
        size_after = sandbox.size_bytes()
        after = [
            _measure(sandbox, q, iterations, monitor, 0.6 + 0.3 * i / len(queries))
            for i, q in enumerate(queries)
        ]
    compared = [compare_query(q, b, a) for q, b, a in zip(queries, before, after, strict=True)]
    notes = [
        "Times are client-side, on one connection, on a copy without production load.",
    ]
    for request in generate or []:
        notes.append(
            f"{request.rows} made-up rows were added to {request.table} in the copy. Their "
            "values are regular, so selectivity and timings differ from real data."
        )
    if failed:
        notes.append("The change failed, so nothing was measured after it.")
    return ExperimentResult(
        isolation=sandbox.isolation, engine=sandbox.engine, version=sandbox.version,
        outcome=overall(steps, compared), steps=steps, queries=compared,
        size_before_bytes=size_before, size_after_bytes=size_after, notes=notes,
    )  # fmt: skip


def finish(sandbox: Sandbox, work: Callable[[], ExperimentResult]) -> ExperimentResult:
    """Run the experiment and always destroy the sandbox."""
    try:
        result = work()
    except BaseException:
        sandbox.destroy()
        raise
    result.cleaned = sandbox.destroy()
    if not result.cleaned:
        result.notes.append("The disposable copy could not be deleted; delete it by hand.")
    return result


def unsupported(engine: str) -> Any:
    raise ExperimentRefused(
        f"an experiment cannot be conducted safely on {engine}: no isolation method is implemented"
    )
