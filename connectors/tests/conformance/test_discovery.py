"""Metadata discovery, snapshots, fingerprints and diffs against real databases."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from dbchangelab_connectors.sdk.adapter import Adapter, Session
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryCancelled,
    DiscoveryMonitor,
    DiscoveryOptions,
    ObjectOrigin,
    SchemaObject,
    Snapshot,
)
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.schema_diff import ChangeType, diff_objects
from tests.conformance.discovery_fixtures import (
    ANY,
    FACTORIES,
    SECRET_VALUE,
    DiscoveryFixture,
)
from tests.conformance.targets import RO_PASSWORD, Target

pytestmark = pytest.mark.conformance

_seeded: set[str] = set()


@pytest.fixture
def fixture(target: Target) -> DiscoveryFixture:
    fx = FACTORIES[target.adapter_id](target)
    if target.id not in _seeded:
        fx.seed()
        _seeded.add(target.id)
    return fx


@pytest.fixture
def snapshot(
    fixture: DiscoveryFixture, adapter: Adapter, target: Target, context: AdapterContext
) -> Snapshot:
    # Closed before the test changes the schema: DuckDB cannot write to a file that is open.
    with adapter.open(adapter.parse_config(*target.ro), context=context) as session:
        return session.discover()


def _get(obj: dict[str, Any], dotted: str) -> Any:
    value: Any = obj
    for part in dotted.split("."):
        assert isinstance(value, dict) and part in value, f"missing attribute {dotted}"
        value = value[part]
    return value


def _check(objects: dict[str, SchemaObject], expected: dict[str, dict[str, Any]]) -> None:
    missing = sorted(set(expected) - set(objects))
    assert not missing, f"objects not discovered: {missing}"
    for key, attrs in expected.items():
        for attr, want in attrs.items():
            got = _get(objects[key].definition, attr)
            if want is ANY:
                assert got not in (None, "", []), f"{key}.{attr} is empty"
            else:
                assert got == want, f"{key}.{attr}: {got!r} != {want!r}"


@pytest.mark.proves("metadata.discovery")
def test_discovers_native_objects(
    target: Target, fixture: DiscoveryFixture, snapshot: Snapshot
) -> None:
    objects = {o.key: o for o in snapshot.objects}
    _check(objects, fixture.expected)
    # Every parent reference resolves inside the snapshot.
    for obj in snapshot.objects:
        assert obj.parent_key is None or obj.parent_key in objects, obj.key
    for key, reason in fixture.privileged.items():
        assert key in objects or any(reason in lim for lim in snapshot.limitations), (
            f"{key} neither discovered nor explained by a limitation"
        )
    assert snapshot.server.version.startswith(target.version_prefix)
    assert snapshot.complete


@pytest.mark.proves("metadata.discovery")
def test_privileged_objects_are_visible_with_privileges(
    fixture: DiscoveryFixture, admin_session: Session
) -> None:
    if not fixture.privileged:
        pytest.skip("no privilege-dependent objects for this engine")
    objects = {o.key for o in admin_session.discover().objects}
    missing = sorted(set(fixture.privileged) - objects)
    assert not missing, f"not discovered even with the admin account: {missing}"


@pytest.mark.proves("metadata.discovery")
def test_hidden_foreign_key_rules_are_visible_with_privileges(
    target: Target, fixture: DiscoveryFixture, admin_session: Session
) -> None:
    if target.adapter_id != "mariadb":
        pytest.skip("MariaDB hides these rules from read-only accounts")
    objects = {o.key: o for o in admin_session.discover().objects}
    key = next(k for k in objects if k.startswith("foreign_key:") and "fk_product" in k)
    assert objects[key].definition["on_delete"] == "cascade"


@pytest.mark.proves("metadata.sampling")
def test_sampled_structure_is_inferred_and_holds_no_values(
    target: Target, fixture: DiscoveryFixture, snapshot: Snapshot
) -> None:
    if not fixture.inferred:
        pytest.skip("sampling does not apply to this engine")
    objects = {o.key: o for o in snapshot.objects}
    _check(objects, fixture.inferred)
    for key in fixture.inferred:
        assert objects[key].origin is ObjectOrigin.INFERRED
    dump = snapshot.model_dump_json()
    assert SECRET_VALUE not in dump
    assert "@example.test" not in dump
    assert RO_PASSWORD not in dump


@pytest.mark.proves("schema.fingerprint")
def test_fingerprint_is_stable_and_option_independent(
    fixture: DiscoveryFixture, ro_session: Session, snapshot: Snapshot
) -> None:
    again = ro_session.discover()
    assert again.fingerprint == snapshot.fingerprint
    lean = ro_session.discover(
        DiscoveryOptions(
            include_statistics=False, include_source=False, sample_documents=0, sample_keys=0
        )
    )
    assert lean.fingerprint == snapshot.fingerprint
    assert all(not o.statistics for o in lean.objects)
    assert not any(o.origin is ObjectOrigin.INFERRED for o in lean.objects)
    assert snapshot.recompute_fingerprint() == snapshot.fingerprint


@pytest.mark.proves("schema.snapshot")
def test_snapshot_is_reproducible_and_self_describing(
    target: Target, adapter: Adapter, snapshot: Snapshot
) -> None:
    assert snapshot.adapter_id == target.adapter_id
    assert snapshot.canonicalization, "canonicalisation rules must be recorded"
    assert snapshot.options == DiscoveryOptions()
    assert snapshot.scope
    restored = Snapshot.model_validate_json(snapshot.model_dump_json())
    assert restored.recompute_fingerprint() == snapshot.fingerprint
    assert len({o.key for o in snapshot.objects}) == len(snapshot.objects)


@pytest.fixture
def mutated(fixture: DiscoveryFixture) -> Iterator[None]:
    fixture.mutate()
    try:
        yield
    finally:
        fixture.revert()


@pytest.mark.proves("schema.diff", "schema.fingerprint")
def test_diff_detects_a_real_schema_change(
    fixture: DiscoveryFixture,
    adapter: Adapter,
    target: Target,
    context: AdapterContext,
    snapshot: Snapshot,
    mutated: None,
) -> None:
    with adapter.open(adapter.parse_config(*target.ro), context=context) as session:
        after = session.discover()
    assert after.fingerprint != snapshot.fingerprint
    changes = {c.key: c for c in diff_objects(snapshot.objects, after.objects)}
    key, kind = fixture.mutation
    assert key in changes, f"{key} not in diff: {sorted(changes)[:20]}"
    assert changes[key].change is ChangeType(kind)
    assert changes[key].structural
    fixture.revert()
    with adapter.open(adapter.parse_config(*target.ro), context=context) as session:
        reverted = session.discover()
    fixture.mutate()  # the fixture's finaliser reverts again
    assert reverted.fingerprint == snapshot.fingerprint
    assert not [c for c in diff_objects(snapshot.objects, reverted.objects) if c.structural]


@pytest.mark.proves("metadata.discovery")
def test_progress_and_cancellation(fixture: DiscoveryFixture, ro_session: Session) -> None:
    progress: list[float] = []
    ro_session.discover(monitor=DiscoveryMonitor(on_progress=lambda f, _m: progress.append(f)))
    assert progress[0] == 0.0 and progress[-1] == 1.0
    calls = 0

    def cancelled() -> bool:
        nonlocal calls
        calls += 1
        return calls > 2

    with pytest.raises(DiscoveryCancelled):
        ro_session.discover(monitor=DiscoveryMonitor(is_cancelled=cancelled))
    # The session is still usable after a cancelled discovery.
    ro_session.ping()
