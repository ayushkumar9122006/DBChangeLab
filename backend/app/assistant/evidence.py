"""Context retrieval: one analysed change as a list of numbered, linkable facts.

The source is the passport document, so the assistant and the passport cannot disagree.
People's names are never included.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any

MAX_ITEMS = 200
MAX_TEXT = 600


@dataclass(frozen=True)
class Evidence:
    id: str
    section: str
    text: str
    link: str  # page of the web app and its query string


class _Collector:
    def __init__(self) -> None:
        self.items: list[Evidence] = []

    def add(self, section: str, text: str, link: str) -> None:
        number = len(self.items) + 1
        self.items.append(Evidence(f"E{number}", section, " ".join(text.split())[:MAX_TEXT], link))


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _change(add: _Collector, doc: dict[str, Any]) -> None:
    analysis = f"change-impact?analysis={doc['change']['analysis_id']}"
    for statement in doc["change"]["statements"]:
        add.add("change", f"The change does this: {statement}.", analysis)
    impact = doc["impact_analysis"]
    for finding in _rows(impact["findings"]):
        add.add(
            "finding",
            f"{finding['severity']} ({finding['confidence']} confidence): {finding['title']}. "
            f"{finding['detail']}",
            analysis,
        )
        if finding.get("recommendation"):
            add.add("recommendation", str(finding["recommendation"]), analysis)
    for check in _rows(impact["checks"]):
        add.add("check", f"Check {check['name']} {check['status']}: {check['reason']}", analysis)
    for impacted in _rows(impact["affected"]):
        for item in _rows(impacted.get("items")):
            where = f" in {item['path']}" if item.get("path") else ""
            how = "directly" if item.get("direct") else "indirectly"
            add.add(
                "dependency",
                f"{item['kind']} {item['label']}{where} depends {how} on "
                f"{impacted['object']} ({item['certainty']}).",
                analysis,
            )


def _results(add: _Collector, doc: dict[str, Any]) -> None:
    compatibility = doc["compatibility"]
    if "report_id" in compatibility:
        link = f"compatibility?report={compatibility['report_id']}"
        for scenario in _rows(compatibility["scenarios"]):
            add.add("compatibility", f"Scenario: {json.dumps(scenario, sort_keys=True)}", link)
        for issue in _rows(compatibility["issues"]):
            add.add("compatibility", f"Issue: {json.dumps(issue, sort_keys=True)}", link)
    contracts = doc["data_contracts"]
    if "run_id" in contracts:
        link = f"contracts?run={contracts['run_id']}"
        for result in _rows(contracts["results"]):
            add.add(
                "contract",
                f"Data contract '{result['name']}' on {result['table']}: {result['outcome']}.",
                link,
            )
    for section, page in (("benchmarks", "experiments?experiment"),
                          ("failure_rehearsals", "rehearsals?rehearsal")):  # fmt: skip
        for run in _rows(doc[section]):
            add.add(section, f"Result: {json.dumps(run['result'], sort_keys=True)}",
                    f"{page}={run['id']}")  # fmt: skip


def _risk(add: _Collector, doc: dict[str, Any]) -> None:
    risk = doc["risk_estimate"]
    if "assessment_id" not in risk:
        return
    link = f"risk?assessment={risk['assessment_id']}"
    add.add("verdict", f"Risk verdict {risk['verdict']}, risk {risk['risk']}, "
            f"confidence {risk['confidence']}.", link)  # fmt: skip
    for reason in _rows(risk["reasons"]):
        add.add("risk_reason", f"{reason['level']}: {reason['detail']}", link)
    if risk.get("duration_s"):
        low, high = risk["duration_s"]
        add.add("estimate", f"Estimated duration {low} to {high} seconds.", link)
    for missing in risk.get("missing_evidence", []):
        add.add("missing", f"Missing evidence: {missing}", link)
    add.add("recommendation", f"Rollout strategy: {risk['strategy']}", link)
    for recommendation in risk.get("recommendations", []):
        add.add("recommendation", str(recommendation), link)


def _verification(add: _Collector, doc: dict[str, Any]) -> None:
    runs = doc["post_deployment_verification"]
    if not isinstance(runs, list) or not runs:
        return
    run = max(runs, key=lambda r: r["verified_at"])
    link = "verification"
    add.add("verification", f"Latest post-deployment check: {run['outcome']}.", link)
    for reason in _rows(run["reasons"]):
        add.add("verification_reason", f"{reason['level']}: {reason['detail']}", link)
    queries = run.get("queries") or {}
    for query in _rows(queries.get("compared")):
        add.add(
            "query",
            f"Query {query['state']}: mean {query['before_ms']} ms before and "
            f"{query['after_ms']} ms after, over {query['calls']} calls: {query['text']}",
            link,
        )


def retrieve(document: dict[str, Any]) -> list[Evidence]:
    add = _Collector()
    _change(add, document)
    _risk(add, document)
    _results(add, document)
    _verification(add, document)
    analysis = f"change-impact?analysis={document['change']['analysis_id']}"
    for name, section in document.items():
        if isinstance(section, dict) and section.get("status") == "not_available":
            label = name.replace("_", " ")
            add.add("missing", f"No {label}: {section['reason']}", analysis)
    for limitation in document["limitations"]:
        add.add("limitation", str(limitation), analysis)
    return add.items


def select(items: list[Evidence], question: str, limit: int = MAX_ITEMS) -> list[Evidence]:
    """All items when they fit; otherwise those sharing most words with the question."""
    if len(items) <= limit:
        return items
    words = set(re.findall(r"[a-z0-9_]{3,}", question.lower()))
    always = {"verdict", "risk_reason", "missing"}

    def score(item: Evidence) -> tuple[bool, int]:
        shared = words & set(re.findall(r"[a-z0-9_]{3,}", item.text.lower()))
        return item.section in always, len(shared)

    chosen = {i.id for i in sorted(items, key=score, reverse=True)[:limit]}
    return [i for i in items if i.id in chosen]


def digest(items: list[Evidence]) -> str:
    payload = json.dumps([asdict(i) for i in items], sort_keys=True).encode()
    return hashlib.sha256(payload).hexdigest()
