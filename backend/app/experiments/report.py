"""The reproducible experiment report (pure)."""

from __future__ import annotations

from typing import Any


def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _block(sql: str) -> list[str]:
    return ["```sql", sql.replace("```", ""), "```"]


def markdown(experiment: dict[str, Any]) -> str:
    spec, result = experiment["spec"], experiment["result"]
    lines = [
        "# Experiment report",
        "",
        f"- Experiment: `{experiment['id']}` {_cell(experiment['label'])}".rstrip(),
        f"- Status: {experiment['status']}",
        f"- Created: {experiment['created_at']}",
        f"- Measured runs per query: {spec['iterations']}",
    ]
    if result:
        lines += [
            f"- Outcome: **{result['outcome'].replace('_', ' ')}**",
            f"- Database: {result['engine']} {result['version']}",
            f"- Isolation: {result['isolation']}",
            f"- Copy deleted: {'yes' if result['cleaned'] else 'NO'}",
            f"- Size before / after (bytes): {result['size_before_bytes']} / "
            f"{result['size_after_bytes']}",
        ]
        lines += [f"- Note: {note}" for note in result["notes"]]
    if experiment["error"]:
        lines.append(f"- Not completed: {_cell(experiment['error'])}")
    lines += ["", "## Change", "", *_block(spec["change"])]
    if not result:
        return "\n".join(lines) + "\n"
    lines += ["", "| Statement | Duration (ms) | Error |", "|---|---|---|"]
    lines += [
        f"| {_cell(s['statement'])} | {_ms(s['duration_ms'])} | {_cell(s['error'] or '')} |"
        for s in result["steps"]
    ]
    lines += ["", "## Queries", ""]
    lines += ["| # | Outcome | p50 before | p50 after | p95 before | p95 after | Rows |",
              "|---|---|---|---|---|---|---|"]  # fmt: skip
    for number, q in enumerate(result["queries"], 1):
        before, after = q["before"], q["after"] or {}
        rows = f"{before['rows']} → {after.get('rows')}"
        lines.append(
            f"| {number} | {q['outcome'].replace('_', ' ')} | {_ms(before['p50_ms'])} | "
            f"{_ms(after.get('p50_ms'))} | {_ms(before['p95_ms'])} | {_ms(after.get('p95_ms'))} "
            f"| {rows} |"
        )
    for number, q in enumerate(result["queries"], 1):
        lines += ["", f"### Query {number}", "", *_block(q["query"])]
        for name, measure in (("before", q["before"]), ("after", q["after"])):
            if not measure:
                continue
            if measure["error"]:
                lines.append(f"- {name}: {_cell(measure['error'])}")
            elif measure["plan"]:
                steps = " → ".join(
                    n["operation"] + (f" {n['relation']}" if n["relation"] else "")
                    for n in measure["plan"]["nodes"]
                )
                lines.append(f"- Plan {name}: {_cell(steps)}")
    return "\n".join(lines) + "\n"
