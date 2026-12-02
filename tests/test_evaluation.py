import pytest

from research_agent.domain import Document, ResearchTask, RunState
from research_agent.evaluation import domain_groups, score_cases
from research_agent.tools import assess_with_evidence


def test_domain_evaluation_has_balanced_labels_and_counts_failed_outputs():
    groups = domain_groups()
    assert len({g["id"] for g in groups}) == 24
    assert {d: sum(g["dimension"] == d for g in groups) for d in
            ("benchmark", "competitor", "supplier", "talent")} == dict.fromkeys(
                ("benchmark", "competitor", "supplier", "talent"), 6)
    assert all(set(g["claims"]) == {"support", "contradict", "unverified"} for g in groups)
    score = score_cases([{"expected": "support", "actual": "support", "passed": True},
                         {"expected": "contradict", "actual": None, "passed": False, "error": "invalid"}])
    assert score["accuracy"] == .5
    assert score["labels"]["contradict"]["recall"] == 0
    assert score["confusion_matrix"]["contradict"]["error"] == 1


async def test_verified_evidence_survives_spurious_resolved_gap_without_changing_task(harness, store, monkeypatch):
    claim = "The complete ranking was published in May."
    task = ResearchTask(id="test", dimension="competitor", goal=claim, done_when="Verify the publication date",
                        missing=["release date", "evaluation coverage"])
    source = Document(id="doc_test", title="Publication", url="https://example.com/rank",
                      text=claim, source="test", kind="full_text")

    async def generate(state, stage, instruction, context, schema, **kwargs):
        return schema.model_validate({"claim": claim, "verdict": "support", "rationale": "Exact match",
            "citations": [{"document_id": source.id, "quote": claim}],
            "resolved_gaps": ["release date", "invented scope"]})

    monkeypatch.setattr(harness.model, "generate", generate)
    state = RunState(run_id="demo", mode="demo", local_day=store.billing_day(), prompt=claim)
    result = await assess_with_evidence(harness.model, harness.skills, state, task, claim, "", [source])
    assert result.verdict == "support" and result.resolved_gaps == ["release date"]
    assert task.missing == ["release date", "evaluation coverage"]


async def test_scheduler_ignores_running_evaluation_and_resumes_research(harness, store, monkeypatch):
    from research_agent.scheduler import scheduler_loop

    for run_id in ("eval_legacy", "unfinished_research"):
        state = RunState(run_id=run_id, mode="demo", local_day=store.billing_day(), prompt="Synthetic test")
        store.create_run(state)

    resumed = []

    async def run(*, resume_id):
        resumed.append(resume_id)

    async def stop(*args):
        raise InterruptedError

    monkeypatch.setattr(harness, "run", run)
    monkeypatch.setattr("research_agent.scheduler.asyncio.sleep", stop)
    with pytest.raises(InterruptedError):
        await scheduler_loop(harness)
    assert resumed == ["unfinished_research"]
