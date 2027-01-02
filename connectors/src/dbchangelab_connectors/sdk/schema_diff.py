"""Snapshot comparison.

Objects are matched by identity (``kind`` + ``path``), so a renamed object is reported as
removed and added. ``possible_renames`` points out pairs that look like a rename; a snapshot
cannot prove one, so it never changes what the comparison reports.
``statistics`` are never compared.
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


class PossibleRename(BaseModel):
    kind: str
    before_key: str
    after_key: str
    before_path: list[str]
    after_path: list[str]


def _shape(obj: SchemaObject, children: dict[str, list[SchemaObject]]) -> str | None:
    """What the object is apart from its name; None when too little is known to compare."""
    inside = sorted(
        canonical_json([c.kind, c.name, c.definition])
        for c in children.get(obj.key, [])
        # Names of constraints and indexes often follow the table's, so they say nothing.
        if c.kind in ("column", "field")
    )
    if not obj.definition and not inside:
        return None
    return canonical_json([obj.definition, inside])


def possible_renames(
    base: Iterable[SchemaObject], target: Iterable[SchemaObject]
) -> list[PossibleRename]:
    """Objects that went away and appeared in the same place with the same definition, where
    exactly one of each fits. ``base`` and ``target`` hold at least the changed objects."""
    before = {o.key: o for o in base}
    after = {o.key: o for o in target}
    groups: dict[tuple[str, str | None, str], tuple[list[SchemaObject], list[SchemaObject]]] = {}
    for side, (own, other) in enumerate(((before, after), (after, before))):
        children: dict[str, list[SchemaObject]] = {}
        for o in own.values():
            if o.parent_key is not None:
                children.setdefault(o.parent_key, []).append(o)
        for o in own.values():
            # What lies inside a renamed object moved with it: only the outermost is reported.
            inside_a_moved_one = o.parent_key in own and o.parent_key not in other
            if o.key in other or o.origin is not ObjectOrigin.CATALOG or inside_a_moved_one:
                continue
            shape = _shape(o, children)
            if shape is not None:
                groups.setdefault((o.kind, o.parent_key, shape), ([], []))[side].append(o)
    found = [
        PossibleRename(
            kind=kind, before_key=gone[0].key, after_key=new[0].key,
            before_path=gone[0].path, after_path=new[0].path,
        )
        for (kind, _, _), (gone, new) in groups.items()
        if len(gone) == 1 and len(new) == 1
    ]  # fmt: skip
    return sorted(found, key=lambda r: r.before_key)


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
