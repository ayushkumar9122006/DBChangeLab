"""Engine versions verified by the conformance suite for this release.

``data/verified.json`` is generated from real conformance evidence by
``scripts/conformance_report.py``; it is never edited by hand.
"""

from __future__ import annotations

import json
from functools import cache
from importlib import resources
from typing import Any


@cache
def verified_data() -> dict[str, Any]:
    try:
        text = resources.files("dbchangelab_connectors").joinpath("data/verified.json")
        loaded: dict[str, Any] = json.loads(text.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return loaded


def verified_versions(adapter_id: str) -> list[str]:
    adapters: dict[str, Any] = verified_data().get("adapters", {})
    versions: list[str] = adapters.get(adapter_id, {}).get("versions", [])
    return versions


def verified_capabilities(adapter_id: str) -> dict[str, list[str]]:
    """Engine versions on which each capability was proven, keyed by capability."""
    adapters: dict[str, Any] = verified_data().get("adapters", {})
    caps: dict[str, list[str]] = adapters.get(adapter_id, {}).get("capabilities", {})
    return caps
