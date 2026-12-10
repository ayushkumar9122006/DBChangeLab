"""Snapshot comparison.

Objects are matched by identity (``kind`` + ``path``). No rename detection is
attempted: a renamed object is reported as removed and added, because guessing would
fabricate a relationship. ``statistics`` are never compared.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from dbchangelab_connectors.sdk.metadata import ObjectOrigin, SchemaObject, canonical_json

MAX_ATTRIBUTE_DEPTH = 6


class ChangeType(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"


class AttributeChange(BaseModel):
    section: str = Field(description="'definition' or 'details'")
    attribute: str = Field(description="Dotted path inside the section")
    before: Any = None
    after: Any = None
    before_present: bool = True
    after_present: bool = True


class ObjectChange(BaseModel):
    key: str
    kind: str
    path: list[str]
    parent_key: str | None
    origin: ObjectOrigin
    change: ChangeType
    structural: bool = Field(
        description="True when the change affects the fingerprint (catalog definition)."
    )
    attributes: list[AttributeChange] = Field(default_factory=list)


class DiffSummary(BaseModel):
    added: int = 0
    removed: int = 0
    modified: int = 0
    structural: int = 0
    by_kind: dict[str, dict[str, int]] = Field(default_factory=dict)


def _compare(
    section: str, before: Any, after: Any, prefix: str, depth: int, out: list[AttributeChange]
) -> None:
    if isinstance(before, dict) and isinstance(after, dict) and depth < MAX_ATTRIBUTE_DEPTH:
        for k in sorted(set(before) | set(after)):
            name = f"{prefix}.{k}" if prefix else k
            if k not in before:
                out.append(
                    AttributeChange(
                        section=section, attribute=name, after=after[k], before_present=False
                    )
                )
            elif k not in after:
                out.append(
                    AttributeChange(
                        section=section, attribute=name, before=before[k], after_present=False
                    )
                )
            else:
                _compare(section, before[k], after[k], name, depth + 1, out)
    elif canonical_json(before) != canonical_json(after):
        out.append(AttributeChange(section=section, attribute=prefix, before=before, after=after))


def compare_objects(base: SchemaObject, target: SchemaObject) -> list[AttributeChange]:
    out: list[AttributeChange] = []
    _compare("definition", base.definition, target.definition, "", 0, out)
    _compare("details", base.details, target.details, "", 0, out)
    return out


def diff_objects(
    base: Iterable[SchemaObject], target: Iterable[SchemaObject]
) -> list[ObjectChange]:
    before = {o.key: o for o in base}
    after = {o.key: o for o in target}
    changes: list[ObjectChange] = []
    for key in sorted(set(before) | set(after)):
        b, a = before.get(key), after.get(key)
        if b is None and a is not None:
            changes.append(_change(a, ChangeType.ADDED, []))
        elif a is None and b is not None:
            changes.append(_change(b, ChangeType.REMOVED, []))
        elif a is not None and b is not None:
            attrs = compare_objects(b, a)
            if b.origin is not a.origin:
                attrs.append(
                    AttributeChange(
                        section="object", attribute="origin", before=b.origin, after=a.origin
                    )
                )
            if attrs:
                changes.append(_change(a, ChangeType.MODIFIED, attrs))
    return changes


def _change(obj: SchemaObject, change: ChangeType, attrs: list[AttributeChange]) -> ObjectChange:
    structural = obj.origin is ObjectOrigin.CATALOG and (
        change is not ChangeType.MODIFIED or any(c.section == "definition" for c in attrs)
    )
    return ObjectChange(
        key=obj.key,
        kind=obj.kind,
        path=obj.path,
        parent_key=obj.parent_key,
        origin=obj.origin,
        change=change,
        structural=structural,
        attributes=attrs,
    )


def summarize(changes: Iterable[ObjectChange]) -> DiffSummary:
    summary = DiffSummary()
    for c in changes:
        setattr(summary, c.change.value, getattr(summary, c.change.value) + 1)
        if c.structural:
            summary.structural += 1
        per_kind = summary.by_kind.setdefault(c.kind, {})
        per_kind[c.change.value] = per_kind.get(c.change.value, 0) + 1
    return summary
