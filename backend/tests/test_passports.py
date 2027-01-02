"""Change passports from real stored evidence, and their exports."""

from __future__ import annotations

import base64
import hashlib
import io
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import SecretStr
from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import ServiceUnavailable
from app.passports import document, pdf, render, signing
from tests.test_connections import _member
from tests.test_graph import _run_all, demo, demo_databases_ready  # noqa: F401  (fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)


def _pdf_text(data: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


def test_pdf_shows_everything() -> None:
    sql = "SELECT '<b>' & name\n  FROM größe -- 表"
    doc = {"change": {"statements": ["x"], "queries": [sql]},
           "rows": [{"name": "<i>" + "long " * 3000, "ok": True}, {"name": "last", "ok": None}],
           "nested": [{"deep": {"list": ["one", {"two": 2}]}}], "empty": []}  # fmt: skip
    shown = _pdf_text(pdf.to_pdf(doc, "abc", "signed"))
    for part in ("SHA-256 of the document: abc", "signed", "SELECT '<b>' & name", "größe",
                 "\\u8868", "<i>long", "last", "one", "Empty: none"):  # fmt: skip
        assert part in shown.replace("\xa0", " "), part
    assert shown.count("long") == 3000  # a cell longer than a page is split, not cut


def test_exports_show_everything_and_escape_content() -> None:
    hostile = "<script>alert(1)</script> | `x`"
    doc = {"change": {"statements": [hostile]}, "rows": [{"name": hostile, "ok": True}],
           "nested": [{"deep": {"queries": ["SELECT '</pre><b>'"]}}], "empty": []}  # fmt: skip
    md, page = render.markdown(doc, "abc"), render.to_html(doc, "abc")
    assert "<script" not in page and "<b>'" not in page and "&lt;script&gt;" in page
    assert "<script" not in md.split("```")[0] and "\\|" in md
    for output in (md, page):
        assert "SELECT" in output and "Empty" in output and "Deep" in output
    redacted = document.redact({"a": [{"b": "using hunter22 here"}]}, ["hunter22"])
    assert redacted == {"a": [{"b": "using [REDACTED] here"}]}


def test_field_names_shared_with_sql_can_hold_records() -> None:
    doc = {"change": {"source": "sql"}, "runs": [{"queries": {"compared": [{"calls": 8}]}}],
           "queries": [{"text": "SELECT ?"}]}  # fmt: skip
    for output in (render.markdown(doc, "abc"), render.to_html(doc, "abc")):
        assert "{'" not in output and "{&#x27;" not in output  # no raw Python structures
        assert "SELECT ?" in output and "Compared" in output and "```sql" not in output


async def test_passport_seals_the_evidence_of_one_change(
    demo: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
    make_user: Any,
) -> None:
    owner, project, pg = demo["owner"], demo["project_url"], demo["pg"]["id"]
    contract = {"name": "status present", "table": "orders", "severity": "high",
                "rule": {"type": "not_null", "columns": ["status"]}}  # fmt: skip
    await owner.post(f"{project}/contracts", json=contract)
    run = await owner.post(f"{project}/contract-runs", json={"connection_id": pg})
    await _run_all(demo["app"], run.json())
    change = "CREATE INDEX orders_total_idx ON orders (total)"
    analysis = (await owner.post(f"{project}/change-analyses",
                                 json={"connection_id": pg, "sql": change})).json()  # fmt: skip
    url = f"{project}/passports"

    # With only an analysis, everything else says it is not available.
    bare = await owner.post(url, json={"analysis_id": analysis["id"]})
    assert bare.status_code == 201, bare.text
    assert {"risk_estimate", "data_contracts", "approval", "benchmarks"} <= set(
        bare.json()["unavailable"]
    )

    await owner.post(f"{project}/risk-assessments", json={"analysis_id": analysis["id"]})
    full = (await owner.post(url, json={"analysis_id": analysis["id"]})).json()
    doc = full["document"]
    assert doc["schema"]["fingerprint"] and doc["database"]["engine"] == "postgresql"
    assert doc["capability_profile"]["declared"]
    assert doc["data_contracts"]["results"][0]["name"] == "status present"
    assert "samples" not in json.dumps(doc["data_contracts"])
    assert full["verdict"] == doc["risk_estimate"]["verdict"] == "inconclusive"
    assert "workload" in full["unavailable"] and full["outcome"] is None

    exported = await owner.get(f"{url}/{full['id']}/export/json")
    assert "attachment" in exported.headers["content-disposition"]
    body = exported.json()
    assert hashlib.sha256(document.canonical(body["document"])).hexdigest() == body["sha256"]
    for secret in ("password", "postgresql+asyncpg://"):
        assert secret not in exported.text.lower()
    assert "# Change passport" in (await owner.get(f"{url}/{full['id']}/export/md")).text
    page = await owner.get(f"{url}/{full['id']}/export/html")
    assert page.text.startswith("<!doctype html>") and full["sha256"] in page.text
    assert page.text.index("<h2>Change</h2>") < page.text.index("<h2>Risk estimate</h2>")
    printed = await owner.get(f"{url}/{full['id']}/export/pdf")
    assert printed.headers["content-type"] == "application/pdf"
    text_ = _pdf_text(printed.content)
    assert full["sha256"] in text_ and text_.index("Risk estimate") > text_.index("Change")
    assert (await owner.get(f"{url}/{full['id']}/export/docx")).status_code == 422

    approval = {"assessment_id": doc["risk_estimate"]["assessment_id"], "approved": True,
                "override_block": True}  # fmt: skip
    approved = (await owner.post(f"{project}/verifications", json=approval)).json()
    deployed = datetime.now(UTC).isoformat()
    job = await owner.post(f"{project}/connections/{pg}/snapshots", json={})
    await _run_all(demo["app"], job.json())
    runs = f"{project}/verifications/{approved['id']}/runs"
    checked = await owner.post(runs, json={"deployed_at": deployed})
    assert checked.status_code == 200, checked.text
    later = (await owner.post(url, json={"analysis_id": analysis["id"]})).json()
    assert later["outcome"] == "fail"  # the index was never created
    filled = {"approval", "deployment", "post_deployment_verification"}
    assert not filled & set(later["unavailable"])
    assert later["document"]["approval"][0]["approved_by"]
    again = (await owner.get(f"{url}/{full['id']}")).json()
    assert again["sha256"] == full["sha256"] and again["outcome"] is None  # sealed

    assert full["signature"] is None  # no key was configured
    assert (await owner.get(f"{project}/passport-signing-key")).status_code == 404
    original = demo["app"].state.settings
    key = SecretStr(base64.b64encode(bytes(range(32))).decode())
    demo["app"].state.settings = original.model_copy(update={"passport_signing_key": key})
    try:
        signed = (await owner.post(url, json={"analysis_id": analysis["id"]})).json()
        published = (await owner.get(f"{project}/passport-signing-key")).json()
        body = (await owner.get(f"{url}/{signed['id']}/export/json")).json()
        page = await owner.get(f"{url}/{signed['id']}/export/html")
    finally:
        demo["app"].state.settings = original
    digest = hashlib.sha256(document.canonical(body["document"])).hexdigest()
    assert body["signature"]["key_id"] == published["key_id"]
    Ed25519PublicKey.from_public_bytes(base64.b64decode(published["public_key"])).verify(
        base64.b64decode(body["signature"]["value"]),
        published["signed_text"].replace("<sha256>", digest).encode(),
    )
    assert "Ed25519 signature" in page.text

    viewer = await _member(make_user, demo, "viewer@example.com", "viewer")
    assert (await viewer.get(f"{url}/{full['id']}")).status_code == 200
    assert (await viewer.post(url, json={"analysis_id": analysis["id"]})).status_code == 403
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        assert (await conn.execute(text("SELECT count(*) FROM change_passports"))).scalar() == 0
        can_update = text("SELECT has_table_privilege('change_passports', 'UPDATE')")
        assert (await conn.execute(can_update)).scalar() is False


def test_signature_is_checked_with_the_public_key_alone(settings: Any) -> None:
    raw = bytes(range(32))
    key = SecretStr(base64.b64encode(raw).decode())
    signer = signing.signer(settings.model_copy(update={"passport_signing_key": key}))
    assert signer is not None
    digest = hashlib.sha256(b"document").hexdigest()
    public = Ed25519PublicKey.from_public_bytes(signer.public_bytes)
    signature = base64.b64decode(signer.sign(digest))
    public.verify(signature, f"dbchangelab-passport-v1:{digest}".encode())
    with pytest.raises(InvalidSignature):
        public.verify(signature, f"dbchangelab-passport-v1:{digest[::-1]}".encode())
    assert signing.signer(settings) is None
    with pytest.raises(ServiceUnavailable):
        signing.signer(settings.model_copy(update={"passport_signing_key": SecretStr("bad")}))
