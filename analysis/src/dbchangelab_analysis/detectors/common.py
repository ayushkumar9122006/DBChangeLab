"""What the Java, Kotlin, C#, Ruby, PHP and Go detectors share."""

from __future__ import annotations

from tree_sitter import Node

from dbchangelab_analysis.detectors.base import FileContext
from dbchangelab_analysis.detectors.keys import key_pattern
from dbchangelab_analysis.model import (
    Certainty,
    ComponentKind,
    Family,
    Operation,
    Target,
    TargetKind,
)
from dbchangelab_analysis.parsing import StringValue

R, W, D, DDL = Operation.READ, Operation.WRITE, Operation.DELETE, Operation.DDL


def model_fact(
    ctx: FileContext,
    detector: str,
    node: Node,
    symbol: str | None,
    framework: str,
    model: str,
    operation: Operation,
    reason: str,
    family: Family = Family.RELATIONAL,
) -> None:
    """Access through a model class; the scanner resolves the class to its table."""
    fact = ctx.fact(
        detector, node, symbol, Target(kind=TargetKind.MODEL, name=model, family=family),
        operation, Certainty.INFERRED, reason,
    )  # fmt: skip
    ctx.model_refs[fact.id] = (framework, model, True)


def model_definition(
    ctx: FileContext,
    detector: str,
    node: Node,
    framework: str,
    name: str,
    target: Target,
    certainty: Certainty,
    reason: str,
) -> None:
    component = ctx.component(
        ComponentKind.ORM_MODEL, name, node, framework, name, certainty=certainty,
        target=target.name, target_kind=target.kind.value, fields=target.fields,
        family=target.family.value,
    )  # fmt: skip
    fact = ctx.fact(detector, node, name, target, Operation.MAPS, certainty, reason)
    fact.component_id = component.id


def collection_fact(
    ctx: FileContext, detector: str, node: Node, symbol: str | None, name: StringValue,
    operation: Operation, how: str,
) -> None:  # fmt: skip
    ctx.fact(
        detector, node, symbol,
        Target(
            kind=TargetKind.COLLECTION,
            name="(dynamic collection name)" if name.dynamic else name.value,
            family=Family.DOCUMENT, engine="mongodb",
        ),
        operation, Certainty.UNCERTAIN if name.dynamic else Certainty.EXACT, how,
    )  # fmt: skip


def key_fact(
    ctx: FileContext, detector: str, node: Node, symbol: str | None, key: StringValue | None,
    operation: Operation, how: str,
) -> None:  # fmt: skip
    target = Target(kind=TargetKind.KEY_PATTERN, name="*", family=Family.KEY_VALUE, engine="redis")
    if key is None:
        reason = f"{how}; the key is computed elsewhere and cannot be determined statically"
        ctx.fact(detector, node, symbol, target, operation, Certainty.UNCERTAIN, reason)
        return
    pattern, generalised = key_pattern(key.value)
    target.name = pattern
    literal = not key.dynamic and not generalised
    certainty = Certainty.EXACT if literal else Certainty.INFERRED
    if not pattern.replace("*", "").strip(":"):
        certainty = Certainty.UNCERTAIN
    reason = f"{how}; {'literal key' if literal else 'key pattern from its static parts'}"
    ctx.fact(detector, node, symbol, target, operation, certainty, reason)
