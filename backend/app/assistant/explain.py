"""Explanations written from the evidence by rules. No model is involved."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.assistant.evidence import Evidence

Topic = Literal[
    "affects", "depends", "risk", "compatibility", "evidence", "before_deploy", "slower"
]
Kind = Literal["fact", "inference", "recommendation", "unsupported"]


@dataclass(frozen=True)
class Statement:
    kind: Kind
    text: str
    evidence: list[str]


def _facts(items: list[Evidence], *sections: str) -> list[Statement]:
    return [Statement("fact", i.text, [i.id]) for i in items if i.section in sections]


def _advice(items: list[Evidence], *sections: str) -> list[Statement]:
    return [Statement("recommendation", i.text, [i.id]) for i in items if i.section in sections]


def _none(items: list[Evidence], what: str, word: str) -> list[Statement]:
    """Says nothing was found, and why when a section is missing."""
    reasons = [i for i in items if i.section == "missing" and word in i.text.lower()]
    text = f"The stored evidence shows no {what}. This does not show that there is none."
    return [Statement("inference", text, [i.id for i in reasons])]


def _affects(items: list[Evidence]) -> list[Statement]:
    return _facts(items, "change", "finding", "dependency") or _none(items, "effect", "scan")


def _depends(items: list[Evidence]) -> list[Statement]:
    return _facts(items, "dependency") or _none(items, "dependency", "graph")


def _risk(items: list[Evidence]) -> list[Statement]:
    found = _facts(items, "verdict", "risk_reason")
    return found or _none(items, "risk assessment", "risk")


def _compatibility(items: list[Evidence]) -> list[Statement]:
    return _facts(items, "compatibility") or _none(items, "compatibility result", "compatibility")


def _evidence(items: list[Evidence]) -> list[Statement]:
    found = _facts(items, "verdict", "estimate", "contract", "benchmarks",
                   "failure_rehearsals", "compatibility")  # fmt: skip
    return found + _facts(items, "missing")


def _before_deploy(items: list[Evidence]) -> list[Statement]:
    gaps = [
        Statement("recommendation", f"Close this gap: {i.text}", [i.id])
        for i in items
        if i.section == "missing"
    ]
    return gaps + _advice(items, "recommendation")


def _slower(items: list[Evidence]) -> list[Statement]:
    slow = [i for i in items if i.section == "query" and i.text.startswith("Query regressed")]
    if not slow:
        return _none(items, "slower query after deployment", "verif")
    changes = [i.id for i in items if i.section == "change"]
    return [
        *(Statement("fact", i.text, [i.id]) for i in slow),
        Statement(
            "inference",
            "These queries became slower between captures that span this change. That is a "
            "coincidence in time; the evidence does not establish the cause.",
            [i.id for i in slow] + changes,
        ),
        Statement(
            "recommendation",
            "Capture the query plan again and compare it with the earlier one.",
            [i.id for i in slow],
        ),
    ]


TOPICS = {
    "affects": _affects,
    "depends": _depends,
    "risk": _risk,
    "compatibility": _compatibility,
    "evidence": _evidence,
    "before_deploy": _before_deploy,
    "slower": _slower,
}


def explain(topic: Topic, items: list[Evidence]) -> list[Statement]:
    return TOPICS[topic](items)
