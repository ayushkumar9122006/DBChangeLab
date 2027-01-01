"""Aerospike metadata from its info commands."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, ObjectOrigin, SnapshotBuilder

Info = Callable[[str], str]

CANONICALIZATION = (
    "Only chosen settings of a namespace are kept; the others are counters or tuning.",
    "A set exists only while it has held data: it is marked as inferred and left out of the "
    "fingerprint.",
)
_SETTINGS = (
    "replication-factor", "default-ttl", "strong-consistency", "allow-ttl-without-nsup",
    "conflict-resolution-policy", "conflict-resolve-writes", "nsup-period", "storage-engine",
    "stop-writes-sys-memory-pct",
)  # fmt: skip


def _pairs(text: str, separator: str) -> dict[str, str]:
    return dict(p.partition("=")[::2] for p in text.split(separator) if "=" in p)


def _entries(text: str) -> list[dict[str, str]]:
    return [_pairs(entry, ":") for entry in text.split(";") if entry]


def discover_aerospike(
    info: Info, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    options = builder.options
    builder.scope = {"cluster": "one node"}
    names = sorted(n for n in info("namespaces").split(";") if n)
    wanted = [n for n in names if options.wants_namespace(n, system=False)]
    for number, name in enumerate(wanted):
        monitor.step(0.05 + 0.85 * number / max(len(wanted), 1), "Reading namespaces")
        settings = _pairs(info(f"namespace/{name}"), ";")
        namespace = builder.add(
            "namespace",
            [name],
            definition={k: settings[k] for k in _SETTINGS if k in settings},
        )
        sets = _entries(info(f"sets/{name}")) if options.sample_documents > 0 else []
        for entry in sorted(sets, key=lambda e: e.get("set", "")):
            statistics = (
                {"row_count": int(entry.get("objects", 0))} if options.include_statistics else {}
            )
            builder.add(
                "set",
                [name, entry["set"]],
                parent=namespace,
                statistics=statistics,
                origin=ObjectOrigin.INFERRED,
            )
        for entry in sorted(
            _entries(info(f"sindex-list:namespace={name}")), key=lambda e: e.get("indexname", "")
        ):
            builder.add(
                "index",
                [name, entry["indexname"]],
                parent=namespace,
                definition={
                    "set": None if entry.get("set") in (None, "null") else entry["set"],
                    "bin": entry.get("bin"),
                    "type": entry.get("type"),
                    "index_type": entry.get("indextype"),
                    "context": entry.get("context"),
                },
            )
    monitor.step(0.95, "Reading UDF modules")
    modules = [_pairs(m, ",") for m in info("udf-list").split(";") if m]
    for module in sorted(modules, key=lambda m: m.get("filename", "")):
        builder.add(
            "udf_module",
            [module["filename"]],
            definition={"hash": module.get("hash"), "type": module.get("type")},
        )
    builder.limitation("Only the node connected to is asked.")
    return builder.scope
