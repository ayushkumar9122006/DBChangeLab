"""Conformance fixtures and evidence recording.

Each test declares the capabilities it proves with ``@pytest.mark.proves(...)``. After
the run, ``build/conformance/evidence.json`` records, per target and capability,
whether every proving test passed. Unreachable targets are skipped, or fail when
``DBCL_CONFORMANCE_REQUIRE_ALL=1`` (CI) so that a missing database is never reported
as a pass.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import platform
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from dbchangelab_connectors import SDK_VERSION
from dbchangelab_connectors.sdk.adapter import Adapter, Session
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy, HostPolicy
from dbchangelab_connectors.sdk.registry import AdapterRegistry
from tests.conformance.targets import SQLITE_DIR, Target, selected_targets

EVIDENCE = Path(
    os.environ.get(
        "DBCL_CONFORMANCE_EVIDENCE",
        Path(__file__).resolve().parents[2] / "build" / "conformance" / "evidence.json",
    )
)
REQUIRE_ALL = os.environ.get("DBCL_CONFORMANCE_REQUIRE_ALL") == "1"
_results: dict[str, dict[str, Any]] = {}
_reachable: dict[str, bool] = {}


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "proves(*capabilities): capabilities a test proves")


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "target" in metafunc.fixturenames:
        targets = selected_targets()
        metafunc.parametrize("target", targets, ids=[t.id for t in targets], indirect=True)


def _port_open(port: int) -> bool:
    from tests.conformance.targets import HOST

    try:
        with socket.create_connection((HOST, port), timeout=2):
            return True
    except OSError:
        return False


@pytest.fixture(scope="session")
def registry() -> AdapterRegistry:
    return AdapterRegistry.discover()


@pytest.fixture(scope="session")
def context() -> AdapterContext:
    # Loopback is allowed (default policy blocks link-local/metadata only).
    return AdapterContext(
        host_policy=HostPolicy(), filesystem_policy=FilesystemPolicy((str(SQLITE_DIR),))
    )


@pytest.fixture
def target(request: pytest.FixtureRequest) -> Target:
    t: Target = request.param
    if t.port is not None:
        if t.id not in _reachable:
            _reachable[t.id] = _port_open(t.port)
        if not _reachable[t.id]:
            msg = f"{t.id} is not reachable on port {t.port}"
            if REQUIRE_ALL:
                pytest.fail(msg)
            pytest.skip(msg)
    if t.setup is not None and not getattr(t, "_setup_done", False):
        t.setup()
        t._setup_done = True  # type: ignore[attr-defined]
    return t


@pytest.fixture
def adapter(target: Target, registry: AdapterRegistry) -> Adapter:
    reg = registry.get(target.adapter_id)
    assert reg is not None and reg.adapter is not None, reg
    return reg.adapter


@pytest.fixture
def ro_session(adapter: Adapter, target: Target, context: AdapterContext) -> Iterator[Session]:
    with adapter.open(adapter.parse_config(*target.ro), context=context) as session:
        yield session


@pytest.fixture
def admin_session(adapter: Adapter, target: Target, context: AdapterContext) -> Iterator[Session]:
    with adapter.open(adapter.parse_config(*target.admin), context=context) as session:
        yield session


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Any:
    report = yield
    callspec = getattr(item, "callspec", None)
    target = callspec.params.get("target") if callspec else None
    marker = item.get_closest_marker("proves")
    if target is None or marker is None:
        return report
    if report.when == "call" or (report.when == "setup" and not report.passed):
        entry = _results.setdefault(
            target.id, {"adapter": target.adapter_id, "capabilities": {}, "tests": {}}
        )
        outcome = report.outcome
        entry["tests"][item.originalname] = outcome
        rank = {"skipped": 0, "passed": 1, "failed": 2}
        for cap in marker.args:
            # failed beats passed beats skipped: "skipped" means no test proved it.
            current = entry["capabilities"].get(cap, "skipped")
            entry["capabilities"][cap] = max(current, outcome, key=rank.__getitem__)
    return report


def pytest_sessionfinish(session: pytest.Session) -> None:
    if not _results:
        return
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    previous: dict[str, Any] = {}
    if EVIDENCE.exists():
        previous = json.loads(EVIDENCE.read_text()).get("targets", {})
    previous.update(_results)
    EVIDENCE.write_text(
        json.dumps(
            {
                "generated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                "sdk_version": SDK_VERSION,
                "python": platform.python_version(),
                "targets": dict(sorted(previous.items())),
            },
            indent=2,
        )
        + "\n"
    )
