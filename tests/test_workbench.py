import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from research_agent.demo import QUOTE
from research_agent.domain import ClaimAssessment, Document, RunState
from research_agent.providers import ModelError
from research_agent.store import BudgetExceeded
from research_agent.web import create_app

ORIGIN = {"Origin": "http://127.0.0.1"}


@pytest.fixture
def client(harness, settings):
    with TestClient(create_app(settings, harness, schedule=False),
                    base_url=ORIGIN["Origin"], client=("127.0.0.1", 50000)) as session:
        yield session


def test_workbench_starts_one_daily_run_and_displays_its_original_evidence(client, store):
    endpoint = "/api/workbench/daily?mode=demo"
    assert client.post(endpoint, headers={"Origin": "http://other.local"}).status_code == 403
    assert client.post(endpoint, headers=ORIGIN).status_code == 202
    second = client.post(endpoint, headers=ORIGIN)
    assert second.status_code == 200 and second.json()["reused"]
    run_id = second.json()["run_id"]
    progress_url = f"/api/workbench/daily/{run_id}?mode=demo"
    deadline = time.monotonic() + 3
    while (progress := client.get(progress_url).json())["status"] == "running" and time.monotonic() < deadline:
        time.sleep(.01)
    assert progress["events"] and store.report_catalog()["total"] == 1
    assert progress["status"] in {"complete", "partial"}
    page = client.get("/workbench?" + urlencode({"mode": "demo", "run_id": run_id}))
    assert "问问你的日报" in page.text and f'value="{run_id}"' in page.text
    response = client.post("/api/workbench/answer?mode=demo", headers=ORIGIN,
                           json={"question": "模型 A 是全榜第一吗？", "run_ids": [run_id]})
    assert response.status_code == 200
    result = response.json()
    assert result["origin"] == "demo"
    ref = result["references"][result["paragraphs"][0]["refs"][0]]
    assert ref["quote"] == QUOTE
    assert client.get(f"/sources/{ref['document_id']}?mode=demo").status_code == 200


def test_workbench_bills_qa_without_changing_reports_and_rejects_unknown_references(client, settings, store,
                                                                                  harness, monkeypatch):
    settings.mode = "live"
    original = RunState(run_id="research_run", local_day=store.billing_day(), mode="live", prompt="Research")
    store.create_run(original)
    doc = store.save_document(original.run_id, Document(url="https://example.com/evidence",
        title="Original leaderboard", text=QUOTE, source="test", kind="full_text"))
    original.claim_ids = [store.save_claim(original.run_id, "task_a", ClaimAssessment(
        claim="Model A ranks first overall", verdict="contradict", rationale="Overall rank differs.",
        citations=[{"document_id": doc.id, "quote": QUOTE, "stance": "contradict"}]))]
    store.finish(original, "partial")
    before = store.get_run(original.run_id)
    fake_ref = False

    async def generate(state, stage, instructions, context, schema):
        assert stage == "report_question"
        assert context["references"]["E1"]["verdict"] == "contradict"
        assert context["references"]["E1"]["quote"] == QUOTE
        reservation = store.reserve(state, "llm:report_question:test", .004, 0, settings.budget)
        store.settle(reservation, .002)
        return schema.model_validate({"paragraphs": [{"text": "Model B leads overall.",
                                                      "refs": ["fake" if fake_ref else "E1"]}]})

    monkeypatch.setattr(harness.model, "generate", generate)
    payload = {"question": "Who leads overall?", "run_ids": [original.run_id]}
    result = client.post("/api/workbench/answer?mode=live", headers=ORIGIN, json=payload)
    assert result.status_code == 200 and result.json()["estimated_usd"] == .002
    assert result.json()["references"]["E1"]["document_id"] == doc.id
    assert client.get("/api/runs?mode=live").json()[0]["id"] == original.run_id
    assert store.get_run(original.run_id) == before
    assert store.overview_counts()["runs"] == 1 and store.usage(mode="live")["requests"] == 1
    fake_ref = True
    assert client.post("/api/workbench/answer?mode=live", headers=ORIGIN, json=payload).status_code == 502
    assert client.post("/api/workbench/answer?mode=demo", headers=ORIGIN, json=payload).status_code == 404

    async def out_of_budget(*args):
        raise BudgetExceeded

    monkeypatch.setattr(harness.model, "generate", out_of_budget)
    assert client.post("/api/workbench/answer?mode=live", headers=ORIGIN, json=payload).status_code == 429

    async def provider_balance_error(*args):
        raise ModelError("Provider HTTP 402")

    monkeypatch.setattr(harness.model, "generate", provider_balance_error)
    fallback = client.post("/api/workbench/answer?mode=live", headers=ORIGIN, json=payload).json()
    assert fallback["origin"] == "excerpts"
    assert fallback["references"]["E1"]["quote"] == QUOTE
    assert "余额不足" in fallback["gaps"][0]

    no_evidence = RunState(run_id="leads_only", local_day=store.billing_day(), mode="live", prompt="Research")
    store.create_run(no_evidence)
    lead = store.save_document(no_evidence.run_id, Document(url="https://example.com/lead",
        title="Model C headline", text="Model C ranks first, according to an unconfirmed report.", source="test"))
    no_evidence.candidate_ids = [lead.id]
    no_evidence.warnings = ["Execution interrupted: ModelError: Provider HTTP 402"]
    store.finish(no_evidence, "partial")
    status = client.get(f"/api/workbench/daily/{no_evidence.run_id}?mode=live").json()
    assert "余额不足" in status["diagnostic"]
    fallback = client.post("/api/workbench/answer?mode=live", headers=ORIGIN,
                           json={**payload, "run_ids": [no_evidence.run_id]}).json()
    assert fallback["origin"] == "insufficient"
    assert fallback["references"]["L1"]["document_id"] == lead.id
    assert fallback["paragraphs"][1]["text"].startswith("待核验线索")
