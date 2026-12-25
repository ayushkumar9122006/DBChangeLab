"""Regression detection and index/query recommendations from stored captures (pure).

Every recommendation states the evidence it rests on. Confidence is never "high" for a
performance expectation: nothing here has been tried on the database.
"""

from __future__ import annotations

from typing import Any

import sqlglot
from sqlglot import expressions as exp
from sqlglot.errors import SqlglotError

MIN_ROWS = 1000  # smaller tables are not worth a new index
MIN_CALLS = 20  # fewer executions say little about latency
MIN_DELTA_MS = 1.0
FACTOR = 1.5
DIALECTS = {"postgresql": "postgres", "mysql": "mysql", "sqlite": "sqlite"}
_RANGE = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)


def _quote(name: str, dialect: str) -> str:
    return exp.to_identifier(name, quoted=True).sql(dialect=dialect)


def _table_name(table: str, dialect: str) -> str:
    return ".".join(_quote(part, dialect) for part in table.split("."))


def _predicates(where: exp.Expr) -> tuple[list[str], list[str], list[str]]:
    """Columns compared by equality, by range, and columns wrapped in a function. Only
    AND-ed conditions count: an index cannot be suggested from one side of an OR."""
    equal: list[str] = []
    ranged: list[str] = []
    wrapped: list[str] = []
    pending = [where]
    while pending:
        node = pending.pop()
        if isinstance(node, exp.And | exp.Paren):
            pending += [a for a in (node.this, node.args.get("expression")) if a is not None]
            continue
        if isinstance(node, (exp.EQ, exp.In, exp.Is, *_RANGE)):
            sides = [node.this, node.args.get("expression")]
            for side in sides:
                if isinstance(side, exp.Func) and not isinstance(side, exp.Cast):
                    wrapped += [c.name for c in side.find_all(exp.Column)]
            columns = [s for s in sides if isinstance(s, exp.Column)]
            if len(columns) == 1 and not isinstance(node, exp.Is):
                (ranged if isinstance(node, _RANGE) else equal).append(columns[0].name)
    return list(dict.fromkeys(equal)), list(dict.fromkeys(ranged)), wrapped


def _single_table(statement: exp.Expr) -> tuple[exp.Table, exp.Expr] | None:
    tables = list(statement.find_all(exp.Table))
    where = statement.args.get("where")
    if len(tables) != 1 or where is None or isinstance(statement, exp.Insert):
        return None
    return tables[0], where.this


def _find_table(table: exp.Table, stats: list[dict[str, Any]]) -> dict[str, Any] | None:
    wanted = f"{table.db}.{table.name}".strip(".").lower()
    matches = [
        s for s in stats
        if s["table"].lower() == wanted
        or (not table.db and s["table"].lower().split(".")[-1] == wanted)
    ]  # fmt: skip
    return matches[0] if len(matches) == 1 else None


def _missing_indexes(capture: dict[str, Any], dialect: str) -> list[dict[str, Any]]:
    found: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    for query in capture["queries"]:
        try:
            # Removed values are written "?"; a constant lets the statement parse again.
            statement = sqlglot.parse_one(query["text"].replace("?", "0"), read=dialect)
        except (SqlglotError, RecursionError):
            continue
        single = _single_table(statement)
        if single is None:
            continue
        table = _find_table(single[0], capture["tables"])
        if table is None:
            continue
        equal, ranged, wrapped = _predicates(single[1])
        name = table["table"]
        if wrapped:
            found.setdefault(
                (name, ("()", *wrapped)),
                {
                    "kind": "function_on_column", "table": name, "confidence": "low",
                    "problem": f"A condition applies a function to {', '.join(wrapped)} of "
                    f"{name}, so a plain index on the column cannot be used for it.",
                    "evidence": [f"Query {query['fingerprint']}: {query['text']}",
                                 f"{query['calls']} calls, mean {query['mean_ms']:.2f} ms"],
                    "change": "Compare the bare column (transform the value instead), or "
                    "index the expression.",
                    "benefit": "The condition could use an index.",
                    "downside": "Rewriting can change results (case, time zones); an "
                    "expression index adds write cost.",
                    "verification": "Explain the rewritten query and compare the results.",
                },
            )  # fmt: skip
        columns = tuple([*equal, *ranged[:1]])
        rows = table["rows"] or 0
        if not columns or rows < MIN_ROWS:
            continue
        leading = {
            i["columns"][0].lower()
            for i in capture["indexes"]
            if i["table"] == name and i["columns"] and not i["partial"]
        }
        if any(c.lower() in leading for c in (equal or columns)):
            continue
        evidence = [
            f"Query {query['fingerprint']}: {query['text']}",
            f"{query['calls']} calls, {query['total_ms']:.1f} ms in total",
            f"{name} has about {rows} rows and no index starting with {', '.join(columns)}",
        ]
        confidence = "low"
        if query.get("no_index_used"):
            evidence.append(f"The engine ran it {query['no_index_used']} times without an index")
            confidence = "medium"
        elif table.get("full_scans"):
            average = (table.get("full_scan_rows") or 0) // table["full_scans"]
            evidence.append(
                f"{name} was fully scanned {table['full_scans']} times, {average} rows on "
                "average (all queries together)"
            )
            if average >= MIN_ROWS and query["calls"] >= MIN_CALLS:
                confidence = "medium"
        elif table.get("full_scan_rows"):
            evidence.append(f"{table['full_scan_rows']} rows of {name} were read by full scans")
        else:
            continue  # no evidence of scanning
        if (name, columns) in found:
            found[(name, columns)]["evidence"] += evidence[:2]
            continue
        index = _quote(f"ix_{name.split('.')[-1]}_{'_'.join(columns)}"[:60], dialect)
        cols = ", ".join(_quote(c, dialect) for c in columns)
        concurrently = "CONCURRENTLY " if dialect == "postgres" else ""
        found[(name, columns)] = {
            "kind": "missing_index", "table": name, "confidence": confidence,
            "problem": f"A frequent condition on {name} ({', '.join(columns)}) has no index.",
            "evidence": evidence,
            "change": f"CREATE INDEX {concurrently}{index} ON "
            f"{_table_name(name, dialect)} ({cols});",
            "benefit": "Fewer rows read for this condition; the gain was not measured.",
            "downside": "Slower writes, more disk and memory; building it takes I/O and locks.",
            "verification": "Create it on a test copy, explain the query and capture again.",
        }  # fmt: skip
    return list(found.values())


def _index_findings(capture: dict[str, Any], dialect: str) -> list[dict[str, Any]]:
    out = []
    indexes = capture["indexes"]
    for index in indexes:
        table, name, columns = index["table"], index["name"], index["columns"]
        if index["primary"] or index["unique"]:
            continue
        drop = f"DROP INDEX {_quote(name, dialect)};"
        if dialect == "mysql":
            drop = f"DROP INDEX {_quote(name, dialect)} ON {_table_name(table, dialect)};"
        elif dialect == "postgres" and "." in table:
            drop = f"DROP INDEX CONCURRENTLY {_quote(table.split('.')[0], dialect)}." + (
                f"{_quote(name, dialect)};"
            )
        covering = next(
            (
                o for o in indexes
                if o is not index and o["table"] == table and o["method"] == index["method"]
                and not o["partial"] and not index["partial"]
                and "(expression)" not in columns
                and o["columns"][: len(columns)] == columns
                and (len(o["columns"]) > len(columns) or o["unique"] or o["name"] < name)
            ),
            None,
        )  # fmt: skip
        if covering:
            out.append({
                "kind": "redundant_index", "table": table, "confidence": "medium",
                "problem": f"Index {name} on {table} is covered by {covering['name']}.",
                "evidence": [f"{name} ({', '.join(columns)})",
                             f"{covering['name']} ({', '.join(covering['columns'])})"],
                "change": drop, "benefit": "Less write work and disk space.",
                "downside": "The wider index is larger to scan; index hints naming the "
                "dropped index would fail.",
                "verification": "Explain the queries that use it after dropping it on a copy.",
            })  # fmt: skip
        elif index["scans"] == 0:
            since = capture.get("stats_since") or "an unknown time"
            out.append({
                "kind": "unused_index", "table": table, "confidence": "low",
                "problem": f"Index {name} on {table} has not been used.",
                "evidence": [f"0 scans counted on this server since {since}"],
                "change": drop, "benefit": "Less write work and disk space.",
                "downside": "Replicas and rare jobs (month end) may use it; those scans are "
                "not in this count.",
                "verification": "Check every replica and a full business cycle first.",
            })  # fmt: skip
    return out


def recommendations(capture: dict[str, Any]) -> list[dict[str, Any]]:
    dialect = DIALECTS.get(capture["engine"], "postgres")
    order = {"missing_index": 0, "redundant_index": 1, "function_on_column": 2, "unused_index": 3}
    found = _missing_indexes(capture, dialect) + _index_findings(capture, dialect)
    return sorted(found, key=lambda r: (order[r["kind"]], r["table"], r["change"]))


def _interval(before: dict[str, Any], after: dict[str, Any], same_stats: bool) -> tuple[int, float]:
    """Calls and mean of what ran between the captures when the counters allow it,
    otherwise of everything the later capture counted."""
    calls = after["calls"] - before["calls"]
    total = after["total_ms"] - before["total_ms"]
    if same_stats and calls >= 0 and total >= 0:
        return calls, (total / calls if calls else 0.0)
    return after["calls"], after["mean_ms"]


def compare(base: dict[str, Any], head: dict[str, Any]) -> dict[str, Any]:
    """``base`` is the earlier capture. Differences are observations, not causes."""
    same_stats = base["connection_id"] == head["connection_id"] and base.get(
        "stats_since"
    ) == head.get("stats_since")
    before = {q["fingerprint"]: q for q in base["queries"]}
    items = []
    for query in head["queries"]:
        old = before.get(query["fingerprint"])
        item = {"fingerprint": query["fingerprint"], "text": query["text"]}
        if old is None:
            new = {"change": "new", "base_mean_ms": None, "head_mean_ms": query["mean_ms"]}
            items.append({**item, **new, "head_calls": query["calls"]})
            continue
        calls, mean = _interval(old, query, same_stats)
        delta = mean - old["mean_ms"]
        if calls < MIN_CALLS or old["calls"] < MIN_CALLS:
            change = "too_few_calls"
        elif mean >= old["mean_ms"] * FACTOR and delta >= MIN_DELTA_MS:
            change = "regressed"
        elif old["mean_ms"] >= mean * FACTOR and -delta >= MIN_DELTA_MS:
            change = "improved"
        else:
            change = "unchanged"
        items.append({**item, "change": change, "base_mean_ms": old["mean_ms"],
                      "head_mean_ms": mean, "head_calls": calls})  # fmt: skip
    seen = {q["fingerprint"] for q in head["queries"]}
    items += [
        {"fingerprint": k, "text": q["text"], "change": "not_seen", "base_mean_ms": q["mean_ms"],
         "head_mean_ms": None, "head_calls": 0}
        for k, q in before.items() if k not in seen
    ]  # fmt: skip
    order = ["regressed", "new", "improved", "not_seen", "unchanged", "too_few_calls"]
    items.sort(key=lambda i: order.index(i["change"]))
    return {"interval": same_stats, "items": items}
