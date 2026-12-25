"""Retrieval, rule-based explanations, the duration baseline and the model boundary.

The model is a stand-in here: nothing in these tests calls a provider.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest

from app.assistant import duration, evidence, explain
from app.assistant.provider import AnthropicProvider, Reply, _Statement, check
from app.core.config import Settings
from app.core.errors import ServiceUnavailable
from tests.test_connections import _member
from tests.test_graph import _run_all, demo, demo_databases_ready  # noqa: F401  (fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)

ITEMS = [evidence.Evidence("E1", "change", "The change drops a column.", "change-impact")]


def _samples(ratios: list[float]) -> list[duration.Sample]:
    return [duration.Sample(str(i), 1, 1, r, "2026-01-01") for i, r in enumerate(ratios)]


def test_duration_baseline_is_offered_only_when_it_would_have_helped() -> None:
    assert duration.evaluate(_samples([3, 3, 3, 3])).status == "insufficient_data"
    slow = duration.evaluate(_samples([3, 3.1, 2.9, 3, 3.2]))
    assert slow.status == "usable" and slow.correction == 3 and slow.within_range == 0
    assert slow.corrected_error_factor < slow.error_factor  # type: ignore[operator]
    accurate = duration.evaluate(_samples([1, 1, 1, 2, 0.5]))
    assert accurate.status == "no_improvement" and accurate.correction is None


def test_retrieval_reads_the_stored_shapes() -> None:
    item = {"kind": "endpoint", "label": "GET /orders", "path": "app/api.py", "direct": False,
            "certainty": "inferred"}  # fmt: skip
    run = {"verified_at": "2026-01-02", "outcome": "warning", "reasons": [], "queries": {
        "compared": [{"state": "regressed", "before_ms": 1, "after_ms": 9, "calls": 8,
                      "text": "SELECT ?"}]}}  # fmt: skip
    document = {
        "change": {"analysis_id": "a", "statements": ["drop column orders.status"]},
        "impact_analysis": {
            "findings": [],
            "checks": [{"name": "data_types", "status": "skipped", "reason": "No snapshot."}],
            "affected": [{"object": "public.orders", "items": [item]}],
        },
        "risk_estimate": {"status": "not_available", "reason": "none"},
        "compatibility": {}, "data_contracts": {}, "benchmarks": {}, "failure_rehearsals": {},
        "post_deployment_verification": [run], "limitations": [],
    }  # fmt: skip
    items = evidence.retrieve(document)
    texts = [i.text for i in items]
    assert "Check data_types skipped: No snapshot." in texts
    depends = explain.explain("depends", items)
    assert depends[0].text == (
        "endpoint GET /orders in app/api.py depends indirectly on public.orders (inferred)."
    )
    kinds = [s.kind for s in explain.explain("slower", items)]
    assert kinds == ["fact", "inference", "recommendation"]


def test_citations_are_checked_and_retrieval_keeps_the_verdict() -> None:
    raw = [
        _Statement(kind="fact", text="real", evidence=["E1", "E9"]),
        _Statement(kind="fact", text="invented", evidence=["E9"]),
        _Statement(kind="recommendation", text="test it", evidence=[]),
    ]
    kinds = [(s.kind, s.evidence) for s in check(raw, ITEMS)]
    assert kinds == [("fact", ["E1"]), ("unsupported", []), ("recommendation", [])]

    many = [evidence.Evidence(f"E{i}", "finding", f"table number{i}", "x") for i in range(5)]
    many.append(evidence.Evidence("E9", "verdict", "blocked", "x"))
    assert [i.id for i in evidence.select(many, "what about number3?", limit=2)] == ["E3", "E9"]
    nothing = explain.explain("slower", ITEMS)
    assert nothing[0].kind == "inference" and "does not show" in nothing[0].text


async def test_provider_request_and_failures() -> None:
    sent: dict[str, Any] = {}
    answer = '{"statements":[{"kind":"fact","text":"It drops a column.","evidence":["E1"]}]}'

    async def create(**kwargs: Any) -> Any:
        sent.update(kwargs)
        block = SimpleNamespace(type="text", text=answer)
        return SimpleNamespace(stop_reason=sent.pop("stop", "end_turn"), content=[block],
                               model="claude-test")  # fmt: skip

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    provider = AnthropicProvider("unused", "claude-opus-5-6", client)
    reply = await provider.answer("What happens?", ITEMS)
    assert reply.model == "claude-test" and reply.statements[0].evidence == ["E1"]
    assert "[E1] (change)" in sent["messages"][0]["content"] and "tools" not in sent

    async def refused(**_: Any) -> Any:
        return SimpleNamespace(stop_reason="refusal", content=[], model="claude-test")

    client.beta.messages.create = refused
    with pytest.raises(ServiceUnavailable, match="refusal"):
        await provider.answer("What happens?", ITEMS)


class _Recorder:
    def __init__(self) -> None:
        self.seen: list[evidence.Evidence] = []

    async def answer(self, question: str, items: list[evidence.Evidence]) -> Reply:
        self.seen = items
        return Reply("stand-in", [explain.Statement("fact", "An index.", [items[0].id])])


async def test_explanations_cite_real_evidence_and_asking_needs_opt_in(
    demo: dict[str, Any],  # noqa: F811
    make_user: Any,
) -> None:
    owner, project, pg = demo["owner"], demo["project_url"], demo["pg"]["id"]
    org_url = project.split("/projects/")[0]
    analysis = (await owner.post(f"{project}/change-analyses", json={
        "connection_id": pg, "sql": "ALTER TABLE orders DROP COLUMN status"})).json()  # fmt: skip
    await owner.post(f"{project}/risk-assessments", json={"analysis_id": analysis["id"]})
    body = {"analysis_id": analysis["id"], "topic": "risk"}

    viewer = await _member(make_user, demo, "viewer@example.com", "viewer")
    explained = await viewer.post(f"{project}/assistant/explain", json=body)
    assert explained.status_code == 200, explained.text
    answer = explained.json()
    ids = {e["id"] for e in answer["evidence"]}
    assert answer["statements"] and answer["provenance"]["source"] == "rules"
    assert all(set(s["evidence"]) <= ids and s["evidence"] for s in answer["statements"])
    assert any("verdict" in s["text"] for s in answer["statements"])

    question = {"analysis_id": analysis["id"], "question": "What does this change?"}
    ask = f"{project}/assistant/ask"
    off = (await owner.get(f"{org_url}/assistant")).json()
    assert off == {"provider_configured": False, "enabled": False, "model": None}
    assert (await owner.post(ask, json=question)).status_code == 409
    stand_in = demo["app"].state.ai_provider = _Recorder()
    try:
        assert (await owner.post(ask, json=question)).status_code == 409  # not opted in
        assert (
            await viewer.patch(f"{org_url}/assistant", json={"enabled": True})
        ).status_code == 403
        await owner.patch(f"{org_url}/assistant", json={"enabled": True})
        assert (await viewer.post(ask, json=question)).status_code == 403
        asked = await owner.post(ask, json=question)
        assert asked.status_code == 200, asked.text
        assert asked.json()["provenance"]["model"] == "stand-in"
        assert not any("owner@" in i.text for i in stand_in.seen)
    finally:
        del demo["app"].state.ai_provider

    model = await viewer.get(f"{project}/duration-model", params={"connection_id": pg})
    assert model.json()["status"] == "insufficient_data" and model.json()["samples"] == 0


@pytest.mark.skipif(os.environ.get("DBCL_LIVE_AI") != "1", reason="set DBCL_LIVE_AI=1 (paid)")
async def test_live_provider() -> None:
    """One real, paid request. Needs DBCL_ANTHROPIC_API_KEY."""
    provider = AnthropicProvider(os.environ["DBCL_ANTHROPIC_API_KEY"], Settings().ai_model)
    reply = await provider.answer("What does the change do?", ITEMS)
    assert reply.statements and any(s.evidence == ["E1"] for s in reply.statements)
