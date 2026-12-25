"""Deployment risk: estimates, locking, workload exposure, verdict and confidence (pure).

Every figure is either measured (an experiment on a copy) or derived from table size and the
throughput assumptions below, and says which. Nothing is executed here.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# Assumed throughput, deliberately wide (bytes or rows per second). Not measurements.
THROUGHPUT_MB_S = {"scan": (500, 50), "rewrite": (100, 10), "index_build": (100, 10)}
ROWS_PER_S = (100_000, 5_000)
MEASURED_SLACK = 3.0  # production may take this many times longer than an idle copy
EVIDENCE = (
    "application_impact", "workload", "compatibility", "contracts", "experiment", "rehearsal",
)  # fmt: skip
NOT_ESTIMATED = [
    "CPU and memory use", "connection utilisation", "replication lag", "error-rate changes",
]  # fmt: skip
_RISK = {"unknown": 0, "none": 0, "info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


@dataclass
class TableSize:
    bytes: int | None
    rows: int | None
    upper_bound: bool = False  # the whole database file stands in for the table


@dataclass
class Evidence:
    analysis: dict[str, Any]  # operations, findings, checks, risk_level
    sizes: dict[str, TableSize] = field(default_factory=dict)  # by operation table label
    measured: dict[int, float] = field(default_factory=dict)  # operation index -> ms
    workload: dict[str, Any] | None = None  # queries, seconds (statistics window)
    compatibility: dict[str, Any] | None = None  # recommended, issue_count, breaks
    contracts: dict[str, Any] | None = None  # verdict
    experiment: dict[str, Any] | None = None  # outcome, size_delta
    rehearsals: list[str] = field(default_factory=list)  # outcomes
    used: list[dict[str, str]] = field(default_factory=list)  # kind, id, created_at


def _range(low: float, high: float) -> list[float]:
    return [round(low, 2), round(high, 2)]


def _estimate(  # noqa: PLR0911 - one return per kind of work
    op: dict[str, Any], size: TableSize | None, measured: float | None
) -> tuple[list[float] | None, str]:
    """Seconds the statement runs once it has its locks, and where that comes from."""
    if measured is not None:
        seconds = measured / 1000
        return _range(seconds, seconds * MEASURED_SLACK), "measured on a copy without load"
    behaviour = op["behaviour"]
    if op["status"] == "new_object":
        return _range(0, 1), "the object is created by this change and holds no data"
    if behaviour is None or behaviour["work"] == "unknown":
        return None, "what the statement does to the data is not known"
    work = behaviour["work"]
    if work in ("metadata", "none"):
        return _range(0, 1), "catalogue change; does not depend on table size"
    if work == "rows":
        rows = size.rows if size and size.rows is not None else op.get("estimated_rows")
        if rows is None:
            return None, "the number of rows is not known"
        return _range(0, rows / ROWS_PER_S[1]), f"at most {rows} rows; the filter is not evaluated"
    if size is None or size.bytes is None:
        return None, "the table size is not known"
    fast, slow = THROUGHPUT_MB_S[work]
    low = 0 if size.upper_bound else size.bytes / (fast * 1e6)
    what = "database file" if size.upper_bound else "table"
    return (
        _range(low, size.bytes / (slow * 1e6)),
        f"{work.replace('_', ' ')} of a {size.bytes / 1e6:.1f} MB {what} at an assumed "
        f"{slow}-{fast} MB/s",
    )


def _disk(op: dict[str, Any], size: TableSize | None) -> list[float] | None:
    work = (op["behaviour"] or {}).get("work")
    if size is None or size.bytes is None:
        return None
    if work == "rewrite":
        return _range(size.bytes, size.bytes * 2)  # a second copy, plus the log of it
    if work == "index_build":
        return _range(0, size.bytes * 0.5)
    return None


def _queries_on(table: str, workload: dict[str, Any]) -> list[dict[str, Any]]:
    name = re.escape(table.rsplit(".", maxsplit=1)[-1])
    pattern = re.compile(
        rf'\b(from|join|into|update)\s+(only\s+)?([`"]?\w+[`"]?\.)?[`"]?{name}[`"]?(?![\w])',
        re.IGNORECASE,
    )
    return [q for q in workload["queries"] if pattern.search(q["text"])]


def _exposure(operations: list[dict[str, Any]], workload: dict[str, Any]) -> list[dict[str, Any]]:
    """Statements that would wait while a table is locked, from average call rates."""
    out = []
    seconds = workload.get("seconds")
    for table in sorted({o["table"] for o in operations if o["table"]}):
        ops = [o for o in operations if o["table"] == table]
        reads = any(o["blocks_reads"] for o in ops)
        writes = any(o["blocks_writes"] for o in ops)
        matched = _queries_on(table, workload)
        blocked = [q for q in matched if (writes and q["kind"] != "select") or reads]
        calls = sum(q["calls"] for q in blocked)
        rate = calls / seconds if seconds else None
        durations = [o["duration_s"] for o in ops if o["blocks_writes"] or o["blocks_reads"]]
        waiting = None
        if rate is not None and durations and all(durations):
            low, high = (sum(d[i] for d in durations) for i in (0, 1))
            waiting = _range(rate * low, rate * high)
        out.append(
            {
                "table": table, "queries": len(matched), "blocked_queries": len(blocked),
                "blocked_calls_per_s": None if rate is None else round(rate, 3),
                "statements_waiting": waiting,
            }
        )  # fmt: skip
    return out


def _operations(evidence: Evidence) -> list[dict[str, Any]]:
    out = []
    for op in evidence.analysis["operations"]:
        if op["status"] == "already_applied":
            continue
        size = evidence.sizes.get(op["table"] or "")
        behaviour = op["behaviour"] or {}
        duration, basis = _estimate(op, size, evidence.measured.get(op["index"]))
        new = op["status"] == "new_object"
        out.append(
            {
                "index": op["index"], "description": op["description"], "table": op["table"],
                "work": behaviour.get("work", "unknown"), "lock": behaviour.get("lock"),
                # Unknown behaviour is treated as blocking; a new table has no users yet.
                "blocks_reads": not new and behaviour.get("blocks_reads", True),
                "blocks_writes": not new and behaviour.get("blocks_writes", True),
                "duration_s": duration, "basis": basis,
                "extra_disk_bytes": _disk(op, size),
                "table_bytes": size.bytes if size else None,
            }
        )  # fmt: skip
    return out


def _total(operations: list[dict[str, Any]], *, blocking: bool) -> list[float] | None:
    chosen = [o for o in operations if not blocking or o["blocks_writes"]]
    if any(o["duration_s"] is None for o in chosen):
        return None
    return _range(*(sum(o["duration_s"][i] for o in chosen) for i in (0, 1)))


def _missing(evidence: Evidence) -> list[str]:
    checks = {c["name"]: c["status"] for c in evidence.analysis["checks"]}
    present = {
        "application_impact": checks.get("application_impact") == "ran",
        "workload": bool(evidence.workload and evidence.workload["queries"]),
        "compatibility": evidence.compatibility is not None,
        "contracts": evidence.contracts is not None,
        "experiment": evidence.experiment is not None,
        "rehearsal": bool(evidence.rehearsals),
    }
    return [name for name in EVIDENCE if not present[name]]


Add = Callable[[str, str, str], None]


def _check_evidence(evidence: Evidence, add: Add) -> None:
    """What the findings and the recorded runs say."""
    for finding in evidence.analysis["findings"]:
        if finding["severity"] == "critical":
            add("block", "critical_finding", finding["title"])
        elif finding["severity"] in ("high", "medium"):
            add("warning", "finding", finding["title"])
    outcome = (evidence.experiment or {}).get("outcome")
    if outcome in ("change_failed", "queries_broke"):
        add("block", "experiment_failed", f"On a copy: {outcome.replace('_', ' ')}.")
    elif outcome == "slower":
        add("warning", "experiment_slower", "A query became slower on a copy.")
    elif outcome == "inconclusive":
        add("inconclusive", "experiment_inconclusive", "The experiment was inconclusive.")
    bad = {"migration_fails", "left_partial", "not_recovered", "recovery_failed"}
    for ended in sorted(set(evidence.rehearsals) & bad):
        add("warning", "rehearsal", f"A rehearsal ended: {ended.replace('_', ' ')}.")


def _check_compatibility(evidence: Evidence, add: Add) -> None:
    compatibility = evidence.compatibility
    if compatibility and compatibility["breaks"] and compatibility["recommended"] is None:
        add("block", "incompatible", "No rollout order without a breaking issue was found.")
    elif compatibility and compatibility["issue_count"]:
        count = compatibility["issue_count"]
        add("warning", "compatibility", f"{count} compatibility issue(s) in some rollout orders.")
    verdict = (evidence.contracts or {}).get("verdict")
    if verdict == "block":
        add("block", "contracts", "The latest data contract run blocks.")
    elif verdict == "warning":
        add("warning", "contracts", "The latest data contract run has warnings.")
    elif verdict == "inconclusive":
        add("inconclusive", "contracts", "The latest data contract run is inconclusive.")


def _check_blocking(blocking: list[float] | None, max_blocking_s: float | None, add: Add) -> None:
    if blocking is None:
        return
    low, high = blocking
    if max_blocking_s is not None and high > max_blocking_s:
        add("block" if low > max_blocking_s else "warning", "write_blocking_limit",
            f"Writes may be blocked {low}-{high} s; your limit is {max_blocking_s} s.")  # fmt: skip
    elif high > 5:
        add("warning", "write_blocking", f"Writes may be blocked up to {high} s.")


def _reasons(
    evidence: Evidence, operations: list[dict[str, Any]], blocking: list[float] | None,
    required: list[str], missing: list[str], max_blocking_s: float | None,
) -> list[dict[str, str]]:  # fmt: skip
    reasons: list[dict[str, str]] = []

    def add(level: str, code: str, detail: str) -> None:
        reasons.append({"level": level, "code": code, "detail": detail})

    _check_evidence(evidence, add)
    _check_compatibility(evidence, add)
    _check_blocking(blocking, max_blocking_s, add)
    for check in evidence.analysis["checks"]:
        if check["status"] != "ran" and check["name"] != "application_impact":
            add("inconclusive", "analysis_incomplete", f"{check['name']}: {check['reason']}")
    for op in operations:
        if op["duration_s"] is None:
            add("inconclusive", "duration_unknown", f"{op['description']}: {op['basis']}.")
    for name in missing:
        if name in required:
            add("inconclusive", "evidence_missing", f"Required evidence is missing: {name}.")
    order = ["block", "inconclusive", "warning"]
    return sorted(reasons, key=lambda r: order.index(r["level"]))


def _confidence(
    evidence: Evidence, operations: list[dict[str, Any]], missing: list[str]
) -> tuple[str, list[str]]:
    reasons = []
    conclusive = all(c["status"] == "ran" for c in evidence.analysis["checks"])
    unknown = sum(o["duration_s"] is None for o in operations)
    assumed = sum(
        o["work"] in ("scan", "rewrite", "index_build", "rows")
        and o["index"] not in evidence.measured
        for o in operations
    )
    if not conclusive:
        reasons.append("Some analysis checks did not run completely.")
    if unknown:
        reasons.append(f"{unknown} statement(s) have no duration estimate.")
    if assumed:
        reasons.append(f"{assumed} data-dependent statement(s) rest on assumed throughput.")
    if "workload" in missing:
        reasons.append("No workload statistics: the effect on running queries is not known.")
    if "experiment" in missing:
        reasons.append("The change has not been measured on a copy.")
    if not conclusive or unknown:
        return "low", reasons
    if assumed or "workload" in missing or "experiment" in missing:
        return "medium", reasons
    return "high", ["Measured on a copy, with workload statistics and a complete analysis."]


def _recommendations(
    evidence: Evidence, operations: list[dict[str, Any]], engine: str, missing: list[str],
    blocking: list[float] | None,
) -> tuple[str, list[str]]:  # fmt: skip
    rewrites = [o for o in operations if o["work"] == "rewrite" and o["blocks_writes"]]
    advice = sorted(
        {f["recommendation"] for f in evidence.analysis["findings"] if f["recommendation"]}
    )
    if engine == "postgresql":
        # The analysis may already have said this about the statement in question.
        said = any("CONCURRENTLY" in text for text in advice)
        if not said and any(
            o["work"] == "index_build" and o["lock"] == "SHARE" for o in operations
        ):
            advice.append("Build indexes with CREATE INDEX CONCURRENTLY, outside a transaction.")
        if any(o["blocks_writes"] or o["blocks_reads"] for o in operations):
            advice.append("Set a short lock_timeout and retry, so waiting does not queue others.")
    if rewrites:
        advice.append("Avoid the rewrite: add a new column, backfill in batches, then switch.")
    if "experiment" in missing:
        advice.append("Run an experiment with this exact change to replace assumed durations.")
    if "rehearsal" in missing:
        advice.append("Rehearse an interrupted run and the recovery.")
    compatibility = evidence.compatibility or {}
    if compatibility.get("issue_count") or rewrites:
        strategy = "staged: expand, migrate, then contract"
    elif blocking is None:
        strategy = "undetermined"
    elif blocking[1] > 5:
        strategy = "direct, in a low-traffic window"
    else:
        strategy = "direct"
    if compatibility.get("recommended"):
        advice.append(f"Rollout order without a found issue: {compatibility['recommended']}.")
    return strategy, advice[:20]


def assess(
    evidence: Evidence, *, engine: str, required: list[str], max_blocking_s: float | None
) -> dict[str, Any]:
    operations = _operations(evidence)
    total, blocking = _total(operations, blocking=False), _total(operations, blocking=True)
    missing = _missing(evidence)
    reasons = _reasons(evidence, operations, blocking, required, missing, max_blocking_s)
    levels = {r["level"] for r in reasons}
    verdict = next((v for v in ("block", "inconclusive", "warning") if v in levels), "pass")
    risk = evidence.analysis["risk_level"]
    if any(r["level"] == "block" for r in reasons):
        risk = "critical"
    elif blocking and blocking[1] > 60 and _RISK[risk] < _RISK["high"]:
        risk = "high"
    elif levels & {"warning"} and _RISK[risk] < _RISK["medium"]:
        risk = "medium"
    if verdict == "inconclusive" and _RISK[risk] < _RISK["medium"]:
        risk = "unknown"
    confidence, confidence_reasons = _confidence(evidence, operations, missing)
    strategy, advice = _recommendations(evidence, operations, engine, missing, blocking)
    disk = [o["extra_disk_bytes"] for o in operations if o["extra_disk_bytes"]]
    return {
        "verdict": verdict,
        "risk": risk,
        "confidence": confidence,
        "confidence_reasons": confidence_reasons,
        "reasons": reasons,
        "duration_s": total,
        "write_blocking_s": blocking,
        "extra_disk_bytes": _range(*(sum(d[i] for d in disk) for i in (0, 1))) if disk else None,
        "measured_size_change_bytes": (evidence.experiment or {}).get("size_delta"),
        "operations": operations,
        "workload": _exposure(operations, evidence.workload) if evidence.workload else [],
        "strategy": "do not deploy" if verdict == "block" else strategy,
        "recommendations": advice,
        "missing_evidence": missing,
        "not_estimated": NOT_ESTIMATED,
        "evidence": evidence.used,
        "assumptions": [
            "Durations exclude waiting for locks, which depends on long-running transactions.",
            "Locks are assumed to be held until the statement's transaction ends.",
            "Call rates are averages over the statistics window, not peak traffic.",
            "Queries are matched to tables by name.",
        ],
    }
