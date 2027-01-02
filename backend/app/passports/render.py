"""Markdown and HTML views of a passport (pure). Every field of the document is shown."""

from __future__ import annotations

import html
from typing import Any

SQL_KEYS = {"change", "queries", "recovery_sql"}
# Reading order. The database does not keep the order of the keys.
SECTIONS = (
    "passport", "change", "database", "capability_profile", "application_versions", "schema",
    "workload", "dependency_graph", "impact_analysis", "compatibility", "data_contracts",
    "benchmarks", "failure_rehearsals", "risk_estimate", "approval", "deployment",
    "post_deployment_verification", "limitations", "tools", "reproduce",
)  # fmt: skip


def _sections(document: dict[str, Any]) -> list[tuple[str, Any]]:
    rank = {name: number for number, name in enumerate(SECTIONS)}
    return sorted(document.items(), key=lambda item: rank.get(item[0], len(rank)))


def title(key: str) -> str:
    return key.replace("_", " ").capitalize()


def _scalar(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _sql(key: str, value: Any) -> str | None:
    """SQL text to show verbatim. The same field names also hold records elsewhere."""
    if key not in SQL_KEYS or not value:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return ";\n".join(value)
    return None


def _flat(value: Any) -> bool:
    return not isinstance(value, (dict, list)) or value in ({}, [])


def _table(items: list[Any]) -> list[str] | None:
    """The column names when the items are alike and flat enough for a table."""
    if not all(isinstance(i, dict) and all(_flat(v) for v in i.values()) for i in items):
        return None
    columns = list(dict.fromkeys(key for item in items for key in item))
    return columns if 0 < len(columns) <= 8 else None


def _md(value: Any) -> str:
    text = _scalar(value).replace("\r", "").replace("\n", " ")
    # Markdown passes HTML through, and a pipe ends a table cell.
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text.replace("|", "\\|").replace("`", "'")


def _md_block(key: str, value: Any, depth: int) -> list[str]:
    heading = "#" * min(depth, 6)
    if (text := _sql(key, value)) is not None:
        return [f"{heading} {title(key)}", "", "```sql", text.replace("```", "'''"), "```", ""]
    if _flat(value):
        shown = "none" if value in ({}, []) else _md(value)
        return [f"- **{title(key)}:** {shown}"]
    lines = ["", f"{heading} {title(key)}", ""]
    if isinstance(value, dict):
        for k, v in value.items():
            lines += _md_block(str(k), v, depth + 1)
    elif (columns := _table(value)) is not None:
        lines.append("| " + " | ".join(title(c) for c in columns) + " |")
        lines.append("|" + "---|" * len(columns))
        lines += ["| " + " | ".join(_md(i.get(c)) for c in columns) + " |" for i in value]
    else:
        for number, item in enumerate(value, 1):
            if _flat(item):
                lines.append(f"- {_md(item)}")
            else:
                lines += _md_block(f"{key} {number}", item, depth + 1)
    return [*lines, ""]


def markdown(document: dict[str, Any], digest: str, signature: str | None = None) -> str:
    lines = ["# Change passport", "", f"SHA-256 of the document: `{digest}`", ""]
    if signature:
        lines += [f"Ed25519 signature: `{signature}`", ""]
    for key, value in _sections(document):
        lines += _md_block(key, value, 2)
    return "\n".join(lines) + "\n"


def _html(key: str, value: Any, depth: int) -> str:
    esc = html.escape
    level = min(depth, 6)
    heading = f"<h{level}>{esc(title(key))}</h{level}>"
    if (text := _sql(key, value)) is not None:
        return f"{heading}<pre>{esc(text)}</pre>"
    if _flat(value):
        shown = "none" if value in ({}, []) else _scalar(value)
        return f"<p><b>{esc(title(key))}:</b> {esc(shown)}</p>"
    if isinstance(value, dict):
        return heading + "".join(_html(str(k), v, depth + 1) for k, v in value.items())
    if (columns := _table(value)) is not None:
        head = "".join(f"<th>{esc(title(c))}</th>" for c in columns)
        rows = "".join(
            "<tr>" + "".join(f"<td>{esc(_scalar(i.get(c)))}</td>" for c in columns) + "</tr>"
            for i in value
        )
        return f"{heading}<table><tr>{head}</tr>{rows}</table>"
    if all(_flat(item) for item in value):
        return heading + "<ul>" + "".join(f"<li>{esc(_scalar(i))}</li>" for i in value) + "</ul>"
    return heading + "".join(
        _html(f"{key} {n}", item, depth + 1) for n, item in enumerate(value, 1)
    )


STYLE = (
    "body{font:14px system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
    "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:4px;"
    "text-align:left;vertical-align:top;overflow-wrap:anywhere}"
    "pre{background:#f4f4f4;padding:8px;white-space:pre-wrap}"
    "h2{border-bottom:2px solid #333;margin-top:2rem}@media print{body{margin:0}}"
)


def to_html(document: dict[str, Any], digest: str, signature: str | None = None) -> str:
    """One self-contained page without scripts or external resources."""
    body = "".join(_html(key, value, 2) for key, value in _sections(document))
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'\">"
        f"<title>Change passport</title><style>{STYLE}</style><h1>Change passport</h1>"
        f"<p>SHA-256 of the document: <code>{html.escape(digest)}</code></p>"
        + (f"<p>Ed25519 signature: <code>{html.escape(signature)}</code></p>" if signature else "")
        + f"{body}</html>"
    )
