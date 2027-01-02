"""Data contracts on a MongoDB collection: the same rules, as read-only aggregations.

A "column" is a field (dots reach into sub-documents). A missing field counts as null. Values
are compared within one BSON type, so a value of another type is outside a range. Because any
document may lack any field, a field that no document has is reported as an error instead of
letting a mistyped name pass.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from bson import ObjectId

from dbchangelab_connectors.sdk.contracts import (
    MAX_SAMPLES,
    AllowedValues,
    CheckResult,
    Compare,
    Condition,
    Metric,
    NotNull,
    Range,
    Reference,
    RequiredWhen,
    Unique,
    redact_value,
)
from dbchangelab_connectors.sdk.errors import AdapterError

Filter = dict[str, Any]


def _field(name: str) -> str:
    if name.startswith("$") or ".$" in name or "\x00" in name:
        raise ValueError(f"'{name}' is not a field name")
    return name


def _condition(c: Condition) -> Filter:
    name = _field(c.column)
    if c.op == "is_null":
        return {name: None}
    if c.op == "not_null":
        return {name: {"$ne": None}}
    if c.op == "eq":
        return {name: {"$eq": c.value}}
    if c.op == "ne":  # like SQL, a missing value is not "different"
        return {name: {"$nin": [c.value, None]}}
    if c.op == "in":
        return {name: {"$in": c.value}}
    return {name: {{"lt": "$lt", "le": "$lte", "gt": "$gt", "ge": "$gte"}[c.op]: c.value}}


def _all(parts: list[Filter]) -> Filter:
    return {"$and": parts} if parts else {}


def _violation(rule: Any) -> Filter:
    if isinstance(rule, NotNull):
        return {"$or": [{_field(c): None} for c in rule.columns]}
    if isinstance(rule, Range):
        bounds = {"$gte": rule.minimum, "$lte": rule.maximum}
        inside = {op: v for op, v in bounds.items() if v is not None}
        name = _field(rule.column)
        return {"$and": [{name: {"$ne": None}}, {"$nor": [{name: inside}]}]}
    if isinstance(rule, AllowedValues):
        return {_field(rule.column): {"$nin": [*rule.values, None]}}
    if isinstance(rule, RequiredWhen):
        return _all([_condition(rule.when), {"$or": [{_field(c): None} for c in rule.columns]}])
    assert isinstance(rule, Compare)
    left, right = _field(rule.column), _field(rule.other)
    op = {"eq": "$eq", "ne": "$ne", "lt": "$lt", "le": "$lte", "gt": "$gt", "ge": "$gte"}[rule.op]
    return _all([
        {left: {"$ne": None}}, {right: {"$ne": None}},
        {"$expr": {"$not": [{op: [f"${left}", f"${right}"]}]}},
    ])  # fmt: skip


def _get(document: Any, path: str) -> Any:
    for part in path.split("."):
        document = document.get(part) if isinstance(document, dict) else None
    return document


def _shown(name: str, value: Any) -> Any:
    return str(value) if isinstance(value, ObjectId) else redact_value(name, value)


def _measured(
    rule: Metric, scope: Filter, total: int, run: Callable[..., list[Filter]],
    count: Callable[..., int],
) -> CheckResult:  # fmt: skip
    pipeline: list[Filter] = [{"$match": scope}]
    value: Any = total
    if rule.column:
        column = _field(rule.column)
        present = {"$match": _all([scope, {column: {"$ne": None}}])}
        if rule.measure == "count":
            pipeline = [present]
            value = count(pipeline)
        elif rule.measure == "count_distinct":
            pipeline = [present, {"$group": {"_id": f"${column}"}}]
            value = count(pipeline)
        else:
            summary = {"_id": None, "v": {f"${rule.measure}": f"${column}"}}
            pipeline = [present, {"$group": summary}]
            found = run(pipeline)
            value = found[0]["v"] if found else None
            if rule.measure in ("min", "max"):
                value = _shown(column, value)
    return CheckResult(
        outcome="measured", total=total, value=None if value is None else str(value),
        statement=json.dumps(pipeline, default=str),
    )  # fmt: skip


def evaluate_rule(
    session: Any, collection: str, rule: Any, *, sample_limit: int, identify: Sequence[str]
) -> CheckResult:
    """Run one rule. Errors are reported in the result, never as a pass."""
    statement: str | None = None
    prefix = f"{session.config.database}."
    name = collection.removeprefix(prefix)

    def run(pipeline: list[Filter], limit: int = 1, source: str = name) -> list[Filter]:
        return [row[0] for row in session.aggregate(source, pipeline, limit=limit).rows]

    def count(pipeline: list[Filter], source: str = name) -> int:
        found = run([*pipeline, {"$count": "n"}], source=source)
        return int(found[0]["n"]) if found else 0

    try:
        known = session.command("listCollections", 1, nameOnly=True)["cursor"]["firstBatch"]
        existing = {c["name"] for c in known}
        wanted = [
            name,
            *([rule.ref_table.removeprefix(prefix)] if hasattr(rule, "ref_table") else []),
        ]
        if absent := [c for c in wanted if c not in existing]:
            return CheckResult(outcome="error", error=f"no such collection: {', '.join(absent)}")
        scope = _all([_condition(c) for c in rule.where])
        total = count([{"$match": scope}])
        limit = max(0, min(sample_limit, MAX_SAMPLES))

        # Fields whose absence is not itself what the rule reports.
        must_exist = {c.column for c in rule.where}
        if not isinstance(rule, NotNull | RequiredWhen):
            must_exist |= set(rule.columns_used())
        if isinstance(rule, RequiredWhen):
            must_exist.add(rule.when.column)
        checks = [(name, f) for f in sorted(must_exist)]
        if isinstance(rule, Reference):
            checks += [(wanted[1], f) for f in rule.ref_columns]
        for source, field in checks:
            if count([], source=source) and not run(
                [{"$match": {_field(field): {"$exists": True}}}, {"$limit": 1}], source=source
            ):
                return CheckResult(outcome="error", error=f"no document has the field {field}")

        if isinstance(rule, Metric):
            return _measured(rule, scope, total, run, count)

        samples: list[Filter] = []
        if isinstance(rule, Unique):
            keys = [_field(c) for c in rule.columns]
            groups: list[Filter] = [
                {"$match": _all([scope, *({k: {"$ne": None}} for k in keys)])},
                {"$group": {"_id": {f"k{i}": f"${k}" for i, k in enumerate(keys)},
                            "n": {"$sum": 1}}},
                {"$match": {"n": {"$gt": 1}}},
            ]  # fmt: skip
            statement = json.dumps(groups, default=str)
            summed = run([*groups, {"$group": {"_id": None, "v": {"$sum": "$n"}}}])
            violations = int(summed[0]["v"]) if summed else 0
            if violations and limit:
                samples = [
                    {**{k: _shown(k, g["_id"].get(f"k{i}")) for i, k in enumerate(keys)},
                     "n": g["n"]}
                    for g in run([*groups, {"$limit": limit}], limit)
                ]  # fmt: skip
        else:
            if isinstance(rule, Reference):
                fields = [_field(c) for c in rule.columns]
                variables = {f"v{i}": f"${c}" for i, c in enumerate(fields)}
                match = [
                    {"$eq": [f"${_field(ref)}", f"$$v{i}"]}
                    for i, ref in enumerate(rule.ref_columns)
                ]
                broken: list[Filter] = [
                    {"$match": _all([scope, *({c: {"$ne": None}} for c in fields)])},
                    {"$lookup": {
                        "from": wanted[1], "let": variables,
                        "pipeline": [{"$match": {"$expr": {"$and": match}}}, {"$limit": 1}],
                        "as": "_referenced",
                    }},
                    {"$match": {"_referenced": {"$size": 0}}},
                ]  # fmt: skip
            else:
                broken = [{"$match": _all([scope, _violation(rule)])}]
            statement = json.dumps(broken, default=str)
            violations = count(broken)
            if violations and limit:
                shown = list(dict.fromkeys(["_id", *identify, *rule.columns_used()]))
                for document in run([*broken, {"$limit": limit}], limit):
                    samples.append(
                        {f: _shown(f, _get(document, f)) for f in shown
                         if f == "_id" or f in rule.columns_used() or _get(document, f) is not None}
                    )  # fmt: skip
        return CheckResult(
            outcome="violated" if violations else "passed", total=total,
            violations=violations, samples=samples, statement=statement,
        )  # fmt: skip
    except (AdapterError, ValueError) as exc:
        # A server message can quote values from documents: drop anything quoted.
        message = re.sub(r"\"[^\"]*\"|'[^']*'", "…", getattr(exc, "message", str(exc)))
        category = getattr(exc, "category", "invalid_rule")
        return CheckResult(outcome="error", statement=statement, error=f"{category}: {message}")
