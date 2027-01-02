"""Redis metadata discovery.

Redis has no schema. What exists natively is discovered as catalog objects: the logical
database, server settings that change behaviour (eviction policy, persistence), loaded
modules and Redis Functions libraries. Key *patterns* are inferred from a bounded SCAN:
key names are generalised segment by segment and only the patterns are kept, never key
names or values.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from functools import partial
from typing import Any

from dbchangelab_connectors.sdk.errors import PermissionDenied, QueryError
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    ObjectOrigin,
    SchemaObject,
    SnapshotBuilder,
    clip_text,
)

MAX_PATTERNS = 500
SCAN_COUNT = 200
BATCH = 500

CANONICALIZATION = (
    "Catalog objects are the logical database, behaviour-changing server settings "
    "(maxmemory-policy, persistence), modules and function libraries.",
    "Function library code is fingerprinted by SHA-256; the code is kept in details.",
    "Key patterns are inferred from a SCAN sample: keys are split on ':' and every "
    "segment that is not purely letters, '_' or '-' (up to 32 characters) becomes '*'. "
    "Patterns are marked as inferred and never part of the fingerprint.",
    "Memory limits, versions and counters are details or statistics, not structure.",
)

_KEEP_SEGMENT = re.compile(r"^[A-Za-z_-]{1,32}$")


def generalise_key(key: str) -> str:
    return ":".join(seg if _KEEP_SEGMENT.match(seg) else "*" for seg in key.split(":"))


def _info(raw: Callable[..., Any], section: str) -> dict[str, Any]:
    result = raw("INFO", section)
    return dict(result) if isinstance(result, dict) else {}


def discover_redis(
    session: Any, builder: SnapshotBuilder, monitor: DiscoveryMonitor, *, db: int
) -> dict[str, Any]:
    opts = builder.options
    raw = session._raw
    builder.scope = {"database": db}

    monitor.step(0.05, "Reading server settings")
    memory = _info(raw, "memory")
    persistence = _info(raw, "persistence")
    server = _info(raw, "server")
    builder.add(
        "server",
        ["server"],
        definition={
            "maxmemory_policy": memory.get("maxmemory_policy"),
            "aof_enabled": bool(persistence.get("aof_enabled")),
        },
        details={
            "mode": server.get("redis_mode"),
            "version": server.get("redis_version"),
            "maxmemory_bytes": memory.get("maxmemory"),
        },
        statistics={
            "used_memory_bytes": memory.get("used_memory"),
            "used_memory_peak_bytes": memory.get("used_memory_peak"),
            "rdb_last_save_time": persistence.get("rdb_last_save_time"),
        },
    )

    try:
        modules = _info(raw, "modules")
    except QueryError:
        modules = {}  # INFO modules is not available on every version
    entries = modules.get("modules") or []  # redis-py collects "module:" lines here
    for value in sorted(
        (v for v in entries if isinstance(v, dict) and v.get("name")),
        key=lambda v: str(v["name"]),
    ):
        builder.add("module", [str(value["name"])], definition={"version": value.get("ver")})

    nodes = session.nodes()
    found = [_info(partial(raw, node=n), "keyspace").get(f"db{db}", {}) for n in nodes]
    spaces = [k for k in found if isinstance(k, dict)]
    db_obj = builder.add(
        "keyspace",
        [f"db{db}"],
        statistics={
            "keys": sum(k.get("keys", 0) for k in spaces),
            "keys_with_expiry": sum(k.get("expires", 0) for k in spaces),
            "average_ttl_ms": spaces[0].get("avg_ttl") if len(nodes) == 1 and spaces else None,
        },
    )
    if session.config.cluster:
        builder.limitation(
            f"Redis Cluster with {len(nodes)} masters: keys are counted and sampled on all of "
            "them; settings, modules and function libraries are read from one node."
        )

    monitor.step(0.15, "Reading function libraries")
    version = tuple(int(p) for p in str(server.get("redis_version", "0")).split(".")[:2])
    if version >= (7, 0):
        _functions(raw, builder, opts.include_source)
    else:
        builder.limitation("Redis Functions need Redis 7.0+; not applicable on this server.")

    if opts.sample_keys:
        monitor.step(0.25, "Sampling key patterns")
        _patterns(session, builder, db_obj, opts.sample_keys, monitor)
    builder.limitation(
        "Redis has no schema: key patterns are inferred from a sample and can miss rare patterns."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope


def _functions(raw: Callable[..., Any], builder: SnapshotBuilder, keep_code: bool) -> None:
    try:
        libraries = raw("FUNCTION", "LIST", "WITHCODE")
    except PermissionDenied:
        builder.limitation(
            "The account cannot run FUNCTION LIST; Redis Functions libraries are missing."
        )
        return
    for lib in libraries or []:
        entry = _pairs(lib)
        name = str(entry.get("library_name"))
        code = entry.get("library_code")
        functions = sorted(
            (
                {
                    "name": str(f.get("name")),
                    "flags": sorted(str(x) for x in f.get("flags") or []),
                }
                for f in (_pairs(x) for x in entry.get("functions") or [])
            ),
            key=lambda f: str(f["name"]),
        )
        details: dict[str, Any] = {}
        if keep_code and code is not None:
            clipped, extra = clip_text(str(code))
            extra.pop("source_sha256", None)
            details = {"source": clipped, **extra}
        builder.add(
            "function_library",
            [name],
            definition={
                "engine": entry.get("engine"),
                "functions": functions,
                "source_sha256": hashlib.sha256(str(code).encode()).hexdigest() if code else None,
            },
            details=details,
        )


def _pairs(value: Any) -> dict[str, Any]:
    """RESP2 replies arrive as flat [k, v, k, v] lists, RESP3 as maps."""
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {str(value[i]): value[i + 1] for i in range(0, len(value) - 1, 2)}
    return {}


def _patterns(
    session: Any,
    builder: SnapshotBuilder,
    db_obj: SchemaObject,
    limit: int,
    monitor: DiscoveryMonitor,
) -> None:
    from redis import exceptions as e

    nodes = session.nodes()
    share = -(-limit // len(nodes))  # each master gets its part of the sample
    sampled: list[tuple[Any, list[str]]] = []
    exhaustive = True
    for node in nodes:
        keys: list[str] = []
        cursor = 0
        try:
            while True:
                cursor, batch = session._raw("SCAN", cursor, "COUNT", SCAN_COUNT, node=node)
                keys.extend(batch)
                cursor = int(cursor)
                if cursor == 0 or len(keys) >= share:
                    break
                monitor.step(0.25 + 0.4 * min(1.0, len(keys) / share), "Sampling key patterns")
        except UnicodeDecodeError:
            builder.warn("Some key names are not valid UTF-8; key sampling stopped early.")
        exhaustive = exhaustive and cursor == 0 and len(keys) < share
        keys = keys[:share]
        sampled += [(node, keys[i : i + BATCH]) for i in range(0, len(keys), BATCH)]
    stats: dict[str, dict[str, Any]] = {}
    memory_denied = False
    for number, (node, chunk) in enumerate(sampled, 1):
        pipe = node.pipeline(transaction=False)
        for k in chunk:
            pipe.type(k)
            pipe.pttl(k)
            if not memory_denied:
                pipe.execute_command("MEMORY USAGE", k)
        try:
            results = pipe.execute(raise_on_error=False)
        except e.RedisError as exc:
            builder.warn(f"Key sampling failed: {type(exc).__name__}")
            return
        step = 2 if memory_denied else 3
        for i, k in enumerate(chunk):
            ktype, pttl = results[i * step], results[i * step + 1]
            mem = results[i * step + 2] if step == 3 else None
            if isinstance(mem, e.ResponseError):
                memory_denied = True
                mem = None
            if isinstance(ktype, Exception) or ktype == "none":
                continue  # expired between SCAN and TYPE
            pattern = generalise_key(k)
            if pattern not in stats:
                if len(stats) >= MAX_PATTERNS:
                    builder.warn(f"More than {MAX_PATTERNS} key patterns; the rest was skipped.")
                    break
                stats[pattern] = {"types": {}, "keys": 0, "with_ttl": 0, "memory": []}
            s = stats[pattern]
            s["keys"] += 1
            s["types"][ktype] = s["types"].get(ktype, 0) + 1
            if isinstance(pttl, int) and pttl >= 0:
                s["with_ttl"] += 1
            if isinstance(mem, int):
                s["memory"].append(mem)
        monitor.step(0.65 + 0.3 * number / len(sampled), "Typing keys")
    if memory_denied:
        builder.limitation("MEMORY USAGE is not permitted; per-pattern memory is missing.")
    for pattern, s in sorted(stats.items()):
        mem = s["memory"]
        builder.add(
            "key_pattern",
            [db_obj.name, pattern],
            parent=db_obj,
            origin=ObjectOrigin.INFERRED,
            definition={"types": sorted(s["types"])},
            statistics={
                "sampled_keys": s["keys"],
                "keys_with_ttl": s["with_ttl"],
                "type_counts": dict(sorted(s["types"].items())),
                "average_memory_bytes": round(sum(mem) / len(mem)) if mem else None,
                "sample_exhaustive": exhaustive,
            },
        )
