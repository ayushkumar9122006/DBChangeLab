"""Naming rules that web frameworks share."""

from __future__ import annotations

import re

_IRREGULAR = {"person": "people", "child": "children", "man": "men", "woman": "women"}
_UNCOUNTABLE = {
    "equipment", "information", "money", "species", "series", "news", "metadata", "sheep", "fish",
}  # fmt: skip


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def plural(name: str) -> str:
    """The last word of a snake_case name in the plural, by the rules frameworks share."""
    head, _, last = name.rpartition("_")
    if last in _UNCOUNTABLE:
        return name
    if last in _IRREGULAR:
        last = _IRREGULAR[last]
    elif last.endswith("y") and last[-2:-1] not in "aeiou":
        last = last[:-1] + "ies"
    elif last.endswith(("s", "x", "z", "ch", "sh")):
        last += "es"
    else:
        last += "s"
    return f"{head}_{last}" if head else last


def singular(name: str) -> str:
    """The reverse of :func:`plural`, for the regular cases."""
    head, _, last = name.rpartition("_")
    known = next((s for s, p in _IRREGULAR.items() if p == last), None)
    if last in _UNCOUNTABLE:
        return name
    if known:
        last = known
    elif last.endswith("ies") and len(last) > 4:
        last = last[:-3] + "y"
    elif last.endswith(("sses", "xes", "zes", "ches", "shes", "uses")):
        last = last[:-2]
    elif last.endswith("s") and not last.endswith("ss"):
        last = last[:-1]
    return f"{head}_{last}" if head else last
