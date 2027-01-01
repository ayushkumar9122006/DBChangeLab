"""Prometheus metadata: its rules and configuration, and metrics inferred from recent data."""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

import yaml

from dbchangelab_connectors.document.couchdb_discovery import _source
from dbchangelab_connectors.sdk.errors import PermissionDenied, QueryError
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    ObjectOrigin,
    SnapshotBuilder,
    clip_text,
)

CANONICALIZATION = (
    "Metrics and labels exist only as data. They are inferred from the chosen period, marked as "
    "inferred and never part of the fingerprint.",
    "Expressions, annotations and relabelling are compared by SHA-256. Evaluation times, rule "
    "health and firing alerts are not structure.",
    "A rule is named after its group and itself; its labels are added only where one group has "
    "several rules of that name.",
)
MAX_METRICS = 1000
_JOB = (
    "scrape_interval", "scrape_timeout", "metrics_path", "scheme", "honor_labels",
    "honor_timestamps", "sample_limit", "label_limit", "scrape_native_histograms",
)  # fmt: skip


def _digest(value: Any) -> str:
    return _source(json.dumps(value, sort_keys=True, default=str))[0]


def _rules(builder: SnapshotBuilder, groups: list[dict[str, Any]]) -> None:
    for group in groups:
        place = [group["file"], group["name"]]
        parent = builder.add(
            "rule_group",
            place,
            definition={"interval_s": group.get("interval"), "limit": group.get("limit", 0)},
        )
        names = Counter((r["type"], r["name"]) for r in group["rules"])
        for rule in group["rules"]:
            name, labels = rule["name"], rule.get("labels") or {}
            if names[rule["type"], name] > 1:
                name += json.dumps(labels, sort_keys=True)
            digest, source = _source(rule["query"])
            definition = {"expression_sha256": digest, "labels": sorted(labels.items())}
            if rule["type"] == "alerting":
                definition |= {
                    "for_s": rule.get("duration", 0),
                    "keep_firing_for_s": rule.get("keepFiringFor", 0),
                    "annotations_sha256": _digest(rule.get("annotations") or {}),
                }
            builder.add(
                f"{rule['type']}_rule",
                [*place, name],
                parent=parent,
                definition=definition,
                details=(
                    {"expression": clip_text(source)[0]} if builder.options.include_source else {}
                ),
            )


def _configuration(builder: SnapshotBuilder, text: str, flags: dict[str, str]) -> None:
    # Prometheus itself replaces the secrets in this text. Addresses, parameters and everything
    # not named here are left out all the same.
    config = yaml.safe_load(text) or {}
    overall = config.get("global") or {}
    builder.add(
        "configuration",
        ["global"],
        definition={
            "scrape_interval": overall.get("scrape_interval"),
            "evaluation_interval": overall.get("evaluation_interval"),
            "external_labels": sorted(overall.get("external_labels") or {}),
            "retention_time": flags.get("storage.tsdb.retention.time"),
            "retention_size": flags.get("storage.tsdb.retention.size"),
            "remote_write": len(config.get("remote_write") or []),
            "remote_read": len(config.get("remote_read") or []),
            "alertmanagers": len((config.get("alerting") or {}).get("alertmanagers") or []),
        },
    )
    for job in config.get("scrape_configs") or []:
        builder.add(
            "scrape_job",
            [job["job_name"]],
            definition={
                **{key: job[key] for key in _JOB if key in job},
                "target_sources": sorted(
                    k for k in job if k.endswith("_sd_configs") or k == "static_configs"
                ),
                "relabelling_sha256": _digest(
                    [job.get("relabel_configs"), job.get("metric_relabel_configs")]
                ),
            },
        )


def discover_prometheus(
    read: Callable[..., Any], builder: SnapshotBuilder, monitor: DiscoveryMonitor, hours: int
) -> dict[str, Any]:
    builder.scope = {"lookback_hours": hours}
    monitor.step(0.05, "Reading rules")
    _rules(builder, read("/rules")["groups"])
    monitor.step(0.2, "Reading the configuration")
    try:
        _configuration(builder, read("/status/config")["yaml"], read("/status/flags"))
    except (PermissionDenied, QueryError):
        builder.limitation("The server does not show its configuration: scrape jobs are missing.")

    if builder.options.sample_documents > 0:
        monitor.step(0.3, "Reading metrics")
        start = {"start": int(time.time()) - hours * 3600}
        names = sorted(read("/label/__name__/values", start))
        described: dict[str, list[dict[str, str]]] = read("/metadata", {"limit_per_metric": 5})
        for n, name in enumerate(names[:MAX_METRICS]):
            monitor.step(0.3 + 0.65 * n / min(len(names), MAX_METRICS), "Reading labels")
            about = _about(described, name)
            metric = builder.add(
                "metric",
                [name],
                definition={"types": sorted({a["type"] for a in about if a.get("type")})},
                details={"help": clip_text(about[0].get("help", ""))[0] if about else None},
                origin=ObjectOrigin.INFERRED,
            )
            selector = json.dumps(name)
            try:
                labels = read("/labels", {**start, "match[]": f"{{__name__={selector}}}"})
            except QueryError:
                builder.limitation("The labels of some metrics could not be read.")
                continue
            for label in labels:
                if label != "__name__":
                    builder.add("label", [name, label], parent=metric, origin=ObjectOrigin.INFERRED)
        if len(names) > MAX_METRICS:
            builder.limitation(f"Only the first {MAX_METRICS} metrics are kept.")
        builder.limitation(f"Metrics and labels are those with data in the last {hours} hours.")
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope


def _about(described: dict[str, list[dict[str, str]]], name: str) -> list[dict[str, str]]:
    """Type and help are kept under the family's name, without the suffix of its series."""
    for suffix in ("", "_total", "_bucket", "_count", "_sum"):
        if name.endswith(suffix) and (found := described.get(name.removesuffix(suffix))):
            return found
    return []
