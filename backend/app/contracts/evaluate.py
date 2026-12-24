"""Verdicts, before-and-after comparison and the evidence report (pure; no I/O)."""

from __future__ import annotations

from typing import Any

BLOCKING = {"critical", "high"}


def verdict(results: list[dict[str, Any]]) -> str:
    """A run with a contract that could not be evaluated is never a pass."""
    violated = [r for r in results if r["outcome"] == "violated"]
    if any(r["severity"] in BLOCKING for r in violated):
        return "block"
    if not results or any(r["outcome"] == "error" for r in results):
        return "inconclusive"
    return "warning" if violated else "pass"


def counts(results: list[dict[str, Any]]) -> dict[str, int]:
    found: dict[str, int] = {}
    for r in results:
        found[r["outcome"]] = found.get(r["outcome"], 0) + 1
    return found


def _change(base: dict[str, Any], head: dict[str, Any]) -> tuple[str, str | None]:
    if base["version"] != head["version"]:
        return "not_comparable", "The contract changed between the runs."
    if "error" in (base["outcome"], head["outcome"]):
        return "not_comparable", "The contract could not be evaluated in one of the runs."
    note: str | None = None
    if base["total"] != head["total"]:
        note = f"Rows in scope changed from {base['total']} to {head['total']}."
    if head["outcome"] == "measured":
        return ("unchanged" if base["value"] == head["value"] else "value_changed"), note
    before, after = base["violations"], head["violations"]
    if before == 0 and after:
        return "newly_violated", note
    if before and after == 0:
        return "fixed", note
    if after > before:
        return "worse", note
    if after < before:
        return "better", note
    return ("still_violated" if after else "unchanged"), note


def compare(base: list[dict[str, Any]], head: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_base = {r["contract_id"]: r for r in base}
    by_head = {r["contract_id"]: r for r in head}
    items = []
    for key in [*by_head, *(k for k in by_base if k not in by_head)]:
        b, h = by_base.get(key), by_head.get(key)
        note: str | None
        if b is None or h is None:
            change, note = "not_comparable", "The contract ran in only one of the two runs."
        else:
            change, note = _change(b, h)
        items.append(
            {"contract_id": key, "name": (h or b or {})["name"], "change": change, "note": note,
             "base": b, "head": h}
        )  # fmt: skip
    return items


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def markdown(run: dict[str, Any]) -> str:
    lines = [
        "# Data contract evidence report",
        "",
        f"- Verdict: **{run['verdict'].upper()}**",
        f"- Run: `{run['id']}` {_cell(run['label'])}".rstrip(),
        f"- Database: {run['engine']} {run['server_version']}",
        f"- Executed: {run['created_at']}",
        "- Queries were read-only. Sample values are redacted. Each count is what the database",
        "  returned at the time; the contracts ran one after another, not in one transaction.",
        "",
        "| Contract | Version | Severity | Table | Outcome | Rows in scope | Violations | Value |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in run["results"]:
        cells = [
            r["name"], r["version"], r["severity"], r["table"], r["outcome"],
            "" if r["total"] is None else r["total"],
            "" if r["violations"] is None else r["violations"],
            r["value"] or "",
        ]  # fmt: skip
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    for r in run["results"]:
        lines += ["", f"## {_cell(r['name'])}", ""]
        if r["error"]:
            lines.append(f"Not evaluated: {_cell(r['error'])}")
        if r["total"] == 0:
            lines.append("No rows were in scope, so nothing was actually tested.")
        if r["statement"]:
            lines += ["```sql", r["statement"].replace("```", ""), "```"]
        if r["samples"]:
            lines.append("Samples (redacted):")
            lines += ["", *(f"- `{_cell(s).replace('`', '')}`" for s in r["samples"])]
    return "\n".join(lines) + "\n"
