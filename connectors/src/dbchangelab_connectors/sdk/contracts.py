"""Data contracts: declarative rules about the data, compiled to each engine's SQL.

There is deliberately no free-form SQL: a rule names tables, columns and values, which are
quoted or escaped by sqlglot for the dialect. Every statement goes through the session's
read-only ``query``. Sample rows are redacted before they leave this module.
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import re
import uuid
from collections.abc import Sequence
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlglot import exp

from dbchangelab_connectors.sdk.adapter import QueryResult
from dbchangelab_connectors.sdk.errors import AdapterError

MAX_SAMPLES = 20
Name = Annotated[str, Field(min_length=1, max_length=128)]
Columns = Annotated[list[Name], Field(min_length=1, max_length=16)]
Scalar = bool | int | float | str
CompareOp = Literal["eq", "ne", "lt", "le", "gt", "ge"]

_OPERATORS: dict[str, type[exp.Expr]] = {
    "eq": exp.EQ, "ne": exp.NEQ, "lt": exp.LT, "le": exp.LTE, "gt": exp.GT, "ge": exp.GTE,
}  # fmt: skip
_SENSITIVE = re.compile(
    r"pass|secret|token|api_?key|email|mail|phone|mobile|name|address|street|zip|postal|ssn|"
    r"social|birth|dob|card|iban|account|salary|balance|credential|session|cookie|ip_?addr",
    re.IGNORECASE,
)


def _check_value(value: Scalar) -> Scalar:
    if isinstance(value, str) and (len(value) > 500 or "\\" in value or "\x00" in value):
        # Backslashes are escaped differently per engine and SQL mode; refuse them.
        raise ValueError("text values may not contain backslashes or NUL (max 500 characters)")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("numbers must be finite")
    return value


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Condition(_Model):
    column: Name
    op: CompareOp | Literal["in", "is_null", "not_null"]
    value: Scalar | list[Scalar] | None = None

    @model_validator(mode="after")
    def _value_fits(self) -> Condition:
        if self.op in ("is_null", "not_null"):
            if self.value is not None:
                raise ValueError(f"'{self.op}' takes no value")
        elif self.op == "in":
            if not isinstance(self.value, list) or not 0 < len(self.value) <= 100:
                raise ValueError("'in' takes a list of 1 to 100 values")
            for v in self.value:
                _check_value(v)
        elif self.value is None or isinstance(self.value, list):
            raise ValueError(f"'{self.op}' takes one value")
        else:
            _check_value(self.value)
        return self


class _Rule(_Model):
    where: list[Condition] = Field(default_factory=list, max_length=8)

    def columns_used(self) -> list[str]:
        return [c.column for c in self.where]


class NotNull(_Rule):
    type: Literal["not_null"]
    columns: Columns

    def columns_used(self) -> list[str]:
        return [*self.columns, *super().columns_used()]


class Unique(_Rule):
    type: Literal["unique"]
    columns: Columns

    def columns_used(self) -> list[str]:
        return [*self.columns, *super().columns_used()]


class Range(_Rule):
    type: Literal["range"]
    column: Name
    minimum: int | float | str | None = None
    maximum: int | float | str | None = None

    @model_validator(mode="after")
    def _bounds(self) -> Range:
        if self.minimum is None and self.maximum is None:
            raise ValueError("give a minimum, a maximum or both")
        for v in (self.minimum, self.maximum):
            if v is not None:
                _check_value(v)
        return self

    def columns_used(self) -> list[str]:
        return [self.column, *super().columns_used()]


class AllowedValues(_Rule):
    type: Literal["allowed_values"]
    column: Name
    values: list[Scalar] = Field(min_length=1, max_length=100)

    @field_validator("values")
    @classmethod
    def _safe(cls, values: list[Scalar]) -> list[Scalar]:
        return [_check_value(v) for v in values]

    def columns_used(self) -> list[str]:
        return [self.column, *super().columns_used()]


class RequiredWhen(_Rule):
    type: Literal["required_when"]
    when: Condition
    columns: Columns

    def columns_used(self) -> list[str]:
        return [self.when.column, *self.columns, *super().columns_used()]


class Reference(_Rule):
    type: Literal["reference"]
    columns: Columns
    ref_table: Name
    ref_columns: Columns

    @model_validator(mode="after")
    def _same_length(self) -> Reference:
        if len(self.columns) != len(self.ref_columns):
            raise ValueError("columns and ref_columns must have the same length")
        return self

    def columns_used(self) -> list[str]:
        return [*self.columns, *super().columns_used()]


class Compare(_Rule):
    """A business invariant between two columns of a row, e.g. updated_at >= created_at."""

    type: Literal["compare"]
    column: Name
    op: CompareOp
    other: Name

    def columns_used(self) -> list[str]:
        return [self.column, self.other, *super().columns_used()]


class Metric(_Rule):
    """A measured value to compare before and after a change; it never fails by itself."""

    type: Literal["metric"]
    measure: Literal["count", "count_distinct", "sum", "min", "max"]
    column: Name | None = None

    @model_validator(mode="after")
    def _needs_column(self) -> Metric:
        if self.measure != "count" and self.column is None:
            raise ValueError(f"'{self.measure}' needs a column")
        return self

    def columns_used(self) -> list[str]:
        return [*([self.column] if self.column else []), *super().columns_used()]


Rule = Annotated[
    NotNull | Unique | Range | AllowedValues | RequiredWhen | Reference | Compare | Metric,
    Field(discriminator="type"),
]


class CheckResult(BaseModel):
    outcome: Literal["passed", "violated", "measured", "error"]
    total: int | None = None  # rows in scope
    violations: int | None = None
    value: str | None = None  # metric
    samples: list[dict[str, Any]] = Field(default_factory=list)
    statement: str | None = None  # the violation count (or metric) query that ran
    error: str | None = None


class Queryable(Protocol):
    dialect: str

    def query(self, sql: str, *, max_rows: int = ...) -> QueryResult: ...


def redact_value(column: str, value: Any) -> Any:
    """Keep only what identifies a row or explains a violation without disclosing content."""
    if value is None or isinstance(value, bool):
        return value
    if _SENSITIVE.search(column):
        return "[redacted]"
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (decimal.Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, str):
        return f"[redacted text, {len(value)} characters]"
    return "[redacted]"


def _column(name: str, table: str | None = None) -> exp.Column:
    return exp.column(exp.to_identifier(name, quoted=True), table=table)


def _table(name: str, alias: str | None = None) -> exp.Table:
    schema, _, leaf = name.rpartition(".")
    table = exp.Table(
        this=exp.to_identifier(leaf, quoted=True),
        db=exp.to_identifier(schema, quoted=True) if schema else None,
    )
    if alias:
        table.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
    return table


def _literal(value: Any) -> exp.Expr:
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(value)
    return exp.Literal.string(value)


def _is_null(column: exp.Expr) -> exp.Expr:
    return exp.Is(this=column, expression=exp.Null())


def _condition(c: Condition, table: str | None = None) -> exp.Expr:
    column = _column(c.column, table)
    if c.op == "is_null":
        return _is_null(column)
    if c.op == "not_null":
        return exp.Not(this=_is_null(column))
    if c.op == "in":
        assert isinstance(c.value, list)
        return exp.In(this=column, expressions=[_literal(v) for v in c.value])
    return _OPERATORS[c.op](this=column, expression=_literal(c.value))


def _all(parts: Sequence[exp.Expr]) -> exp.Expr:
    return exp.and_(*parts) if parts else exp.EQ(this=_literal(1), expression=_literal(1))


def _any(parts: Sequence[exp.Expr]) -> exp.Expr:
    return exp.paren(exp.or_(*parts))


def _violation(rule: Any, dialect: str = "") -> exp.Expr:
    """The condition a violating row meets (row-level rules)."""
    if isinstance(rule, NotNull):
        return _any([_is_null(_column(c, "t")) for c in rule.columns])
    if isinstance(rule, Range):
        column = _column(rule.column, "t")
        parts: list[exp.Expr] = []
        if rule.minimum is not None:
            parts.append(exp.LT(this=column.copy(), expression=_literal(rule.minimum)))
        if rule.maximum is not None:
            parts.append(exp.GT(this=column.copy(), expression=_literal(rule.maximum)))
        return _any(parts)
    if isinstance(rule, AllowedValues):
        column = _column(rule.column, "t")
        allowed = exp.In(this=column, expressions=[_literal(v) for v in rule.values])
        return exp.Not(this=allowed)  # NULL is neither: use not_null for that
    if isinstance(rule, RequiredWhen):
        missing = _any([_is_null(_column(c, "t")) for c in rule.columns])
        return exp.and_(_condition(rule.when, "t"), missing)
    if isinstance(rule, Reference):
        present = [exp.Not(this=_is_null(_column(c, "t"))) for c in rule.columns]
        if dialect == "clickhouse":
            # ClickHouse 24.8 rejects correlated subqueries. Referenced NULLs are filtered
            # out, so NOT IN means the same as NOT EXISTS here.
            keys = exp.select(*[_column(c, "r") for c in rule.ref_columns]).from_(
                _table(rule.ref_table, "r")
            )
            keys = keys.where(
                _all([exp.Not(this=_is_null(_column(c, "r"))) for c in rule.ref_columns])
            )
            left = [_column(c, "t") for c in rule.columns]
            row = left[0] if len(left) == 1 else exp.Tuple(expressions=left)
            return exp.and_(*present, exp.Not(this=exp.In(this=row, query=keys.subquery())))
        match = [
            exp.EQ(this=_column(ref, "r"), expression=_column(col, "t"))
            for col, ref in zip(rule.columns, rule.ref_columns, strict=True)
        ]
        found = exp.select(_literal(1)).from_(_table(rule.ref_table, "r")).where(_all(match))
        return exp.and_(*present, exp.Not(this=exp.Exists(this=found)))
    assert isinstance(rule, Compare)
    holds = _OPERATORS[rule.op](this=_column(rule.column, "t"), expression=_column(rule.other, "t"))
    return exp.Not(this=exp.paren(holds))


def _count() -> exp.Expr:
    return exp.alias_(exp.Count(this=exp.Star()), "n")


def evaluate_rule(
    session: Queryable,
    table: str,
    rule: Any,
    *,
    sample_limit: int = 5,
    identify: Sequence[str] = (),
) -> CheckResult:
    """Run one rule. Errors are reported in the result, never as a pass."""
    dialect = session.dialect
    statement: str | None = None

    def run(query: exp.Expr, rows: int = 1) -> QueryResult:
        return session.query(query.sql(dialect=dialect), max_rows=rows)

    try:
        # Names are checked against the table itself: SQLite would otherwise read a quoted
        # unknown column as a string.
        columns = run(exp.select("*").from_(_table(table)).limit(0)).columns
        missing = sorted(set(rule.columns_used()) - set(columns))
        if isinstance(rule, Reference):
            referenced = run(exp.select("*").from_(_table(rule.ref_table)).limit(0)).columns
            missing += [f"{rule.ref_table}.{c}" for c in rule.ref_columns if c not in referenced]
        if missing:
            return CheckResult(outcome="error", error=f"no such column: {', '.join(missing)}")

        scope = [_condition(c, "t") for c in rule.where]
        source = _table(table, "t")

        def select(*what: exp.Expr, extra: Sequence[exp.Expr] = ()) -> exp.Select:
            return exp.select(*what).from_(source.copy()).where(_all([*scope, *extra]))

        total = int(run(select(_count())).rows[0][0])
        limit = max(0, min(sample_limit, MAX_SAMPLES))

        if isinstance(rule, Metric):
            column = _column(rule.column, "t") if rule.column else exp.Star()
            aggregate: exp.Expr
            if rule.measure == "count":
                aggregate = exp.Count(this=column)
            elif rule.measure == "count_distinct":
                aggregate = exp.Count(this=exp.Distinct(expressions=[column]))
            else:
                kinds: dict[str, type[exp.Expr]] = {"sum": exp.Sum, "min": exp.Min, "max": exp.Max}
                aggregate = kinds[rule.measure](this=column)
            query = select(exp.alias_(aggregate, "v"))
            statement = query.sql(dialect=dialect)
            value = run(query).rows[0][0]
            # min/max return a stored value, which gets the same redaction as a sample.
            if rule.measure in ("min", "max") and rule.column:
                value = redact_value(rule.column, value)
            return CheckResult(
                outcome="measured", total=total, statement=statement,
                value=None if value is None else str(value),
            )  # fmt: skip

        if isinstance(rule, Unique):
            keys = [_column(c, "t") for c in rule.columns]
            present = [exp.Not(this=_is_null(k.copy())) for k in keys]
            groups = (
                select(*[k.copy() for k in keys], _count(), extra=present)
                .group_by(*[k.copy() for k in keys])
                .having(exp.GT(this=exp.Count(this=exp.Star()), expression=_literal(1)))
            )
            summed = exp.alias_(exp.Sum(this=exp.column("n")), "v")
            query = exp.select(summed).from_(groups.copy().subquery("d"))
            statement = query.sql(dialect=dialect)
            violations = int(run(query).rows[0][0] or 0)
            sample_query = groups.limit(limit)
        else:
            broken = [_violation(rule, dialect)]
            query = select(_count(), extra=broken)
            statement = query.sql(dialect=dialect)
            violations = int(run(query).rows[0][0])
            shown = list(dict.fromkeys(
                [c for c in identify if c in columns]
                + [c for c in rule.columns_used() if c in columns]
            )) or columns[:1]  # fmt: skip
            sample_query = select(*[_column(c, "t") for c in shown], extra=broken).limit(limit)

        samples = []
        if violations and limit:
            found = run(sample_query, limit)
            for row in found.rows:
                samples.append(
                    {
                        name: row[i] if name == "n" else redact_value(name, row[i])
                        for i, name in enumerate(found.columns)
                    }
                )
        return CheckResult(
            outcome="violated" if violations else "passed", total=total,
            violations=violations, samples=samples, statement=statement,
        )  # fmt: skip
    except AdapterError as exc:
        # A driver message can quote values from rows: drop anything quoted.
        message = re.sub(r"\"[^\"]*\"|'[^']*'", "…", exc.message)
        return CheckResult(outcome="error", statement=statement, error=f"{exc.category}: {message}")
