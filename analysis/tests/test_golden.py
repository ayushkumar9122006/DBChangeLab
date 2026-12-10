"""The demo application's scan result is checked in; any change in what the analyser finds
must show up as a reviewed diff. Regenerate with ``UPDATE_GOLDEN=1 pytest tests/test_golden.py``."""

import difflib
import json
import os
from pathlib import Path

from dbchangelab_analysis import scan_directory

DEMO = Path(__file__).resolve().parents[2] / "demo"
GOLDEN = Path(__file__).parent / "golden" / "demo.json"


def render() -> str:
    result = scan_directory(DEMO)
    data = result.model_dump(mode="json", exclude={"duration_ms"})
    data["stats"] = result.stats()
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


def test_demo_scan_matches_golden() -> None:
    actual = render()
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(actual)
    expected = GOLDEN.read_text()
    if actual != expected:
        diff = "".join(
            difflib.unified_diff(
                expected.splitlines(keepends=True),
                actual.splitlines(keepends=True),
                "golden",
                "actual",
                n=2,
            )
        )
        raise AssertionError(f"scan of demo/ changed:\n{diff[:6000]}")


def test_demo_covers_every_database_family() -> None:
    data = json.loads(GOLDEN.read_text())
    families = {f["target"]["family"] for f in data["facts"]}
    assert {"relational", "document", "key_value"} <= families
    kinds = {c["kind"] for c in data["components"]}
    assert {"endpoint", "job", "orm_model", "migration", "connection"} <= kinds
    assert data["complete"] is True
    assert not [d for d in data["diagnostics"] if d["level"] == "warning"]
