"""Guards and parsers of the QuestDB, Prometheus and Solr adapters, without a server."""

from __future__ import annotations

from typing import Any

import pytest

from dbchangelab_connectors.sdk.errors import ConfigurationError, QueryError, ReadOnlyViolation
from dbchangelab_connectors.sdk.metadata import DiscoveryOptions, SnapshotBuilder
from dbchangelab_connectors.search.solr import SolrSession, assert_read_only_parameters
from dbchangelab_connectors.search.solr_discovery import _configuration as solr_configuration
from dbchangelab_connectors.time_series.prometheus_discovery import (
    _about,
    _configuration,
    _rules,
)
from dbchangelab_connectors.time_series.questdb import refuse_server_functions


@pytest.mark.parametrize(
    "call",
    [
        "simulate_crash('0')",
        "Simulate_Warnings('a', 1)",
        '"flush_query_cache"()',
        "cancel_query(1)",
        "reload_config ()",
        "read_parquet('a')",
        "parquet_scan('a')",
        "import_files()",
        "files('/')",
        "sleep(10)",
    ],
)
def test_questdb_server_functions_are_refused(call: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        refuse_server_functions("select 1 from t where x = " + call)  # noqa: S608


def test_questdb_ordinary_reads_pass() -> None:
    refuse_server_functions("select files, avg(price), 'read_parquet(' from export_log where a=(1)")


@pytest.mark.parametrize("name", ["qt", "stream.url", "shards", "facet.pivot", "json.facet"])
def test_solr_unknown_parameters_are_refused(name: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_parameters({"q": "*:*", name: "x"})


def test_solr_explains_a_refused_host_name() -> None:
    session = object.__new__(SolrSession)
    refused = session._status_error(400, {"message": "Invalid SNI", "status": "400"})
    assert isinstance(refused, ConfigurationError) and "certificate" in refused.message
    other = session._status_error(400, {"error": {"msg": "undefined field x"}})
    assert isinstance(other, QueryError) and other.message == "undefined field x"


def test_solr_handler_settings_are_only_hashed() -> None:
    builder = SnapshotBuilder(DiscoveryOptions())
    parent = builder.add("core", ["c"])
    handlers = {
        "/import": {"class": "x.Import", "defaults": {"password": "synthetic-pw"}},
        "/update": {"class": "solr.UpdateRequestHandler", "useParams": "_UPDATE"},
    }
    solr_configuration(builder, "c", parent, {"requestHandler": handlers})
    assert [o.path for o in builder.objects] == [["c"], ["c", "/import"]]
    assert "synthetic-pw" not in str([o.model_dump() for o in builder.objects])


def test_prometheus_rules_of_one_name_are_told_apart() -> None:
    builder = SnapshotBuilder(DiscoveryOptions())
    rules: list[dict[str, Any]] = [
        {"type": "alerting", "name": "Slow", "query": "a > 1", "labels": {"severity": s}}
        for s in ("page", "ticket")
    ]
    rules.append({"type": "recording", "name": "Slow", "query": "a", "labels": None})
    _rules(builder, [{"file": "f", "name": "g", "rules": rules}])
    assert [o.path[-1] for o in builder.objects] == [
        "g",
        'Slow{"severity": "page"}',
        'Slow{"severity": "ticket"}',
        "Slow",
    ]
    assert not builder.warnings


def test_prometheus_configuration_keeps_no_addresses() -> None:
    builder = SnapshotBuilder(DiscoveryOptions())
    text = """
global: {scrape_interval: 15s, external_labels: {site: hidden-site}}
remote_write: [{url: "https://user:hidden-pw@hidden.example"}]
scrape_configs:
  - job_name: api
    scrape_interval: 5s
    params: {token: [hidden-token]}
    static_configs: [{targets: ["hidden.example:80"]}]
    ec2_sd_configs: [{region: hidden-region}]
    relabel_configs: [{target_label: hidden-label}]
"""
    _configuration(builder, text, {})
    overall, job = builder.objects
    assert overall.definition["remote_write"] == 1
    assert overall.definition["external_labels"] == ["site"]
    assert job.definition["target_sources"] == ["ec2_sd_configs", "static_configs"]
    assert "hidden" not in str([o.model_dump() for o in builder.objects])


def test_prometheus_metric_families() -> None:
    described = {"http": [{"type": "histogram"}], "jobs_total": [{"type": "counter"}]}
    assert _about(described, "http_bucket") == [{"type": "histogram"}]
    assert _about(described, "jobs_total") == [{"type": "counter"}]
    assert _about(described, "other_sum") == []
