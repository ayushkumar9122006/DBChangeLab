"""Unit tests of the engine-independent metadata model (no database needed)."""

from __future__ import annotations

import datetime as dt
import decimal

import pytest

from dbchangelab_connectors.document.mongodb_discovery import FieldStats, bson_type
from dbchangelab_connectors.key_value.redis_discovery import generalise_key
from dbchangelab_connectors.sdk.errors import TimeoutExceeded
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryCancelled,
    DiscoveryMonitor,
    DiscoveryOptions,
    ObjectLimitReached,
    ObjectOrigin,
    SchemaObject,
    SnapshotBuilder,
    canonical_json,
    clip_text,
    object_key,
    schema_fingerprint,
    split_key,
    to_json_value,
)
from dbchangelab_connectors.sdk.schema_diff import ChangeType, diff_objects, summarize


def obj(kind: str, *path: str, **definition: object) -> SchemaObject:
    return SchemaObject(kind=kind, path=list(path), definition=dict(definition))


def test_object_keys_escape_separators() -> None:
    key = object_key("table", ["a/b", "c:d"])
    assert key == "table:a%2Fb/c%3Ad"
    assert split_key(key) == ("table", ["a/b", "c:d"])
    assert object_key("t", ["a", "b/c"]) != object_key("t", ["a/b", "c"])


def test_canonical_json_is_order_independent_and_typed() -> None:
    assert canonical_json({"b": 1, "a": [1, 2]}) == canonical_json({"a": [1, 2], "b": 1})
    assert canonical_json([1, 2]) != canonical_json([2, 1])  # lists keep order
    assert to_json_value(decimal.Decimal("1.50")) == "1.50"
    assert to_json_value(2.0) == 2
    assert to_json_value(float("nan")) == "nan"
    assert to_json_value(b"\x00\x01") == {"$base64": "AAE="}
    assert to_json_value(dt.date(2026, 1, 2)) == "2026-01-02"
    assert to_json_value({3, 1, 2}) == [1, 2, 3]


def test_fingerprint_ignores_order_statistics_details_and_inferred_objects() -> None:
    a = obj("table", "s", "t", engine="x")
    b = obj("column", "s", "t", "c", data_type="int")
    base = schema_fingerprint("pg", [a, b])
    assert schema_fingerprint("pg", [b, a]) == base
    noisy = [
        a.model_copy(update={"statistics": {"rows": 5}, "details": {"owner": "z"}}),
        b,
        SchemaObject(kind="field", path=["f"], origin=ObjectOrigin.INFERRED, definition={"x": 1}),
    ]
    assert schema_fingerprint("pg", noisy) == base
    assert schema_fingerprint("mysql", [a, b]) != base
    changed = obj("column", "s", "t", "c", data_type="bigint")
    assert schema_fingerprint("pg", [a, changed]) != base


def test_diff_reports_added_removed_modified_without_guessing_renames() -> None:
    base = [obj("table", "t", engine="a"), obj("column", "t", "old", type="int")]
    target = [obj("table", "t", engine="b"), obj("column", "t", "new", type="int")]
    changes = {c.key: c for c in diff_objects(base, target)}
    assert changes["column:t/old"].change is ChangeType.REMOVED
    assert changes["column:t/new"].change is ChangeType.ADDED
    mod = changes["table:t"]
    assert mod.change is ChangeType.MODIFIED and mod.structural
    assert [(a.attribute, a.before, a.after) for a in mod.attributes] == [("engine", "a", "b")]
    summary = summarize(changes.values())
    assert (summary.added, summary.removed, summary.modified, summary.structural) == (1, 1, 1, 3)


def test_diff_nested_attributes_and_non_structural_changes() -> None:
    base = SchemaObject(
        kind="c", path=["x"], definition={"v": {"a": 1, "b": 2}}, details={"owner": "u1"}
    )
    target = SchemaObject(
        kind="c", path=["x"], definition={"v": {"a": 1, "c": 3}}, details={"owner": "u2"}
    )
    (change,) = diff_objects([base], [target])
    attrs = {(a.section, a.attribute): a for a in change.attributes}
    assert not attrs[("definition", "v.b")].after_present
    assert not attrs[("definition", "v.c")].before_present
    assert attrs[("details", "owner")].after == "u2"
    only_details = target.model_copy(update={"definition": base.definition})
    (change,) = diff_objects([base], [only_details])
    assert not change.structural
    inferred = SchemaObject(kind="f", path=["p"], origin=ObjectOrigin.INFERRED)
    (change,) = diff_objects([], [inferred])
    assert change.change is ChangeType.ADDED and not change.structural


def test_statistics_are_never_compared() -> None:
    a = obj("table", "t").model_copy(update={"statistics": {"rows": 1}})
    b = obj("table", "t").model_copy(update={"statistics": {"rows": 2}})
    assert diff_objects([a], [b]) == []


def test_builder_enforces_object_limit_and_drops_duplicates() -> None:
    builder = SnapshotBuilder(DiscoveryOptions(max_objects=100))
    builder.add("t", ["a"])
    builder.add("t", ["a"])
    assert len(builder.objects) == 1 and builder.warnings
    for i in range(99):
        builder.add("t", [f"x{i}"])
    with pytest.raises(ObjectLimitReached):
        builder.add("t", ["overflow"])
    assert not builder.complete


def test_builder_drops_statistics_when_disabled() -> None:
    builder = SnapshotBuilder(DiscoveryOptions(include_statistics=False))
    assert builder.add("t", ["a"], statistics={"rows": 3}).statistics == {}


def test_clip_text_keeps_hash_of_full_text() -> None:
    text = "x" * 200_000
    clipped, extra = clip_text(text)
    assert clipped is not None and len(clipped) == 100_000
    assert extra["source_truncated"] and len(extra["source_sha256"]) == 64
    assert clip_text("short") == ("short", {})


def test_monitor_cancellation_and_deadline() -> None:
    with pytest.raises(DiscoveryCancelled):
        DiscoveryMonitor(is_cancelled=lambda: True).step(0.1, "x")
    with pytest.raises(TimeoutExceeded):
        DiscoveryMonitor(deadline_s=1e-9).step(0.1, "x")
    seen: list[float] = []
    DiscoveryMonitor(on_progress=lambda f, _m: seen.append(f)).step(1.5, "x")
    assert seen == [1.0]


def test_redis_key_generalisation_never_keeps_identifiers() -> None:
    assert generalise_key("session:abc123") == "session:*"
    assert generalise_key("user:42:profile") == "user:*:profile"
    assert generalise_key("user:bob@example.com:cart") == "user:*:cart"
    assert generalise_key("counter") == "counter"
    assert generalise_key("{tenant7}:queue") == "*:queue"


def test_document_field_inference_hides_values_and_dynamic_keys() -> None:
    stats = FieldStats()
    stats.add_document({"a": 1, "b": {"c": "s"}, "m": {"user@example.test": 1, "12345": 2}})
    stats.add_document({"a": "x", "items": [{"sku": "k"}]})
    assert stats.paths["a"] == {"int": 1, "string": 1}
    assert "b.c" in stats.paths and "items[].sku" in stats.paths
    assert "m.*" in stats.paths
    assert not any("example" in p or "12345" in p for p in stats.paths)
    assert stats.documents_with["a"] == 2
    assert bson_type(True) == "bool" and bson_type(2**40) == "long" and bson_type(None) == "null"
