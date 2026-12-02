"""Reproducible component evaluation against fixed, synthetic domain cases."""
import asyncio
import json
import random
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from .domain import ClaimAssessment, Document, ResearchTask, RunState, normalized
from .errors import safe_error
from .memory import Memory
from .reporting import atomic_write, write_report
from .settings import ROOT
from .store import Store
from .tools import assess_with_evidence, validate_assessment

LABELS = ("support", "contradict", "unverified")


def score_cases(rows):
    matrix = {label: dict.fromkeys((*LABELS, "error"), 0) for label in LABELS}
    for row in rows:
        actual = row["actual"] if row["passed"] or "error" not in row else "error"
        matrix[row["expected"]][actual or "error"] += 1
    scores = {}
    for label in LABELS:
        tp = matrix[label][label]
        expected = sum(matrix[label].values())
        predicted = sum(r[label] for r in matrix.values())
        scores[label] = {"true_positive": tp, "expected": expected, "predicted": predicted,
                         "precision": tp / predicted if predicted else None,
                         "recall": tp / expected if expected else None,
                         "f1": 2 * tp / (predicted + expected) if predicted + expected else None}
    passed = sum(row["passed"] for row in rows)
    return {"accuracy": passed / len(rows) if rows else None, "labels": scores, "confusion_matrix": matrix,
            "errors": sum("error" in row for row in rows),
            "macro_f1": sum(s["f1"] or 0 for s in scores.values()) / len(LABELS)}


def _recall_summary(rows):
    summary = {}
    for mode in ("all", "lexical", "cross_language"):
        selected = [row for row in rows if mode == "all" or row["query_type"] == mode]
        ranks = [row["rank"] for row in selected]
        hit1 = ranks.count(1)
        hit8 = sum(rank is not None for rank in ranks)
        summary[mode] = {"queries": len(ranks), "hit_at_1": hit1, "hit_at_8": hit8,
                         "recall_at_1": hit1 / len(ranks), "recall_at_8": hit8 / len(ranks),
                         "mrr_at_8": sum(1 / rank for rank in ranks if rank) / len(ranks)}
    return summary


def evaluate_retrieval(settings):
    """Index fixed public-safe fixtures in an isolated database and invoke production recall."""
    groups = domain_groups()
    with TemporaryDirectory(prefix="research-retrieval-eval-") as temporary:
        store = Store(Path(temporary) / "eval.sqlite3", settings.schedule.timezone)
        try:
            state = RunState(run_id="eval_retrieval", mode="demo", local_day=store.billing_day(),
                             prompt="Isolated memory retrieval evaluation")
            store.create_run(state)
            targets = {}
            corpus = []
            for group in groups:
                doc = fixture_document(group).model_copy(update={"id": ""})
                saved = store.save_document(state.run_id, doc)
                targets[group["id"]] = saved.id
                corpus.append(saved)
                # Near-topic discovery leads do not contain the source's exact facts.
                for topic, text in (("announcement", "Consult the finalized record for confirmed scope and measurements."),
                                    ("monitoring", "This notice tracks a related question. Details remain pending.")):
                    distractor = Document(url=f"{doc.url}/{topic}", title=f"{doc.title} {topic}",
                                          text=f"{doc.title}. {text}", source="evaluation", kind="snippet",
                                          dimension=doc.dimension)
                    corpus.append(store.save_document(state.run_id, distractor))
            memory = Memory(store, settings)
            measurements = {}
            for name in ("fts", "hybrid"):
                if name == "hybrid":
                    for start in range(0, len(corpus), 30):
                        memory.index(corpus[start:start + 30])
                    with store.lock:
                        indexed = store.db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
                    if indexed != len(corpus):
                        continue
                rows = []
                for group in groups:
                    for query_type, query in group["queries"].items():
                        results = memory.recall(query, limit=8, semantic=name == "hybrid")
                        rank = next((i for i, item in enumerate(results, 1) if item["id"] == targets[group["id"]]), None)
                        rows.append({"id": group["id"], "query_type": query_type, "rank": rank})
                if name == "hybrid" and memory.embedding_status != "active":
                    continue
                measurements[name] = {"metrics": _recall_summary(rows), "cases": rows}
            return {"documents": len(corpus), "gold_documents": len(groups),
                    "embedding_status": memory.embedding_status, "measurements": measurements,
                    "scope": "Synthetic fixed corpus and queries. Not open-web discovery recall."}
        finally:
            store.close()


def domain_groups():
    return json.loads((ROOT / "evals/domain_cases.json").read_text())


def fixture_document(group):
    return Document(id="fixture_" + group["id"], url="https://evaluation.invalid/" + group["id"],
                    title=group["title"], text=group["text"], source="evaluation", kind="full_text",
                    dimension=group["dimension"])


async def _domain_eval(harness, state, offset, limit, concurrency):
    jobs = [(group, label, claim) for group in domain_groups() for label, claim in group["claims"].items()]
    random.Random(1729).shuffle(jobs)
    jobs = jobs[offset:offset + limit if limit is not None else None]
    gate = asyncio.Semaphore(concurrency)

    async def grade(group, label, claim):
        doc = fixture_document(group)
        task = ResearchTask(id="eval_" + group["id"], dimension=group["dimension"], goal=claim,
                            done_when="Judge the exact assertion using the source.", priority=3)
        row = {"id": f"{group['id']}-{label}", "dimension": group["dimension"], "expected": label,
               "actual": None, "passed": False}
        async with gate:
            try:
                result = await assess_with_evidence(harness.model, harness.skills, state, task, claim, "", [doc],
                                                    report=True)
                row.update(actual=result.verdict, passed=result.verdict == label, assessment=result.model_dump())
            except Exception as exc:
                row["error"] = safe_error(exc)
            harness.store.event(state.run_id, "evaluation_case", row)
        return row

    return list(await asyncio.gather(*(grade(*job) for job in jobs)))


async def evaluate(harness, *, suite="smoke", offset=0, limit=None, concurrency=4):
    s, store = harness.settings, harness.store
    if s.mode != "live":
        raise ValueError("Labeled model evaluation requires live model mode")
    state = RunState(run_id="eval_" + uuid.uuid4().hex[:12], mode=s.mode,
                     local_day=datetime.now(ZoneInfo(s.schedule.timezone)).date().isoformat(),
                     prompt="Labeled synthetic evidence evaluation; not a daily intelligence run.")
    store.create_run(state, status="evaluating")
    results = []
    try:
        if suite == "domain":
            results = await _domain_eval(harness, state, offset, limit, concurrency)
        for case in (json.loads((ROOT / "evals/cases.json").read_text()) if suite == "smoke" else []):
            document = Document(id="fixture_" + case["id"], url="https://evaluation.invalid/" + case["id"],
                                title="Synthetic labeled evaluation fixture", text=case["text"],
                                source="evaluation", kind="full_text")
            try:
                result = await harness.model.generate(state, "evaluation", "Evaluate the exact claim using only "
                    "the supplied synthetic source. A mismatch of version or advertised versus delivered scope "
                    "is unverified unless directly contradicted. Copy exact source quotes. Return JSON.",
                    {"claim": case["claim"], "missing_fields": [], "evidence": [document.model_dump()]},
                    ClaimAssessment, report=True)
                validate_assessment(result, [document])
                if normalized(result.claim) != normalized(case["claim"]):
                    raise ValueError("Assessment changed the claim under review")
                passed = result.verdict == case["expected"]
                row = {"id": case["id"], "expected": case["expected"], "actual": result.verdict,
                       "passed": passed, "assessment": result.model_dump()}
            except Exception as exc:
                row = {"id": case["id"], "expected": case["expected"], "actual": None, "passed": False,
                       "error": safe_error(exc)}
            results.append(row)
            store.event(state.run_id, "evaluation_case", row)
        state.phase = "done"
        usage_events = [e["payload"] for e in store.events(state.run_id, limit=1000) if e["kind"] == "model_usage"]
        summary = {"run_id": state.run_id, "suite": suite, "offset": offset,
                   "passed": sum(r["passed"] for r in results), "total": len(results),
                   "metrics": score_cases(results),
                   "provider_models": dict(Counter(e["provider_model"] for e in usage_events)),
                   "scope": "Synthetic labeled evidence; real model. Not real-world accuracy or full-agent quality.",
                   "usage": store.usage(run_id=state.run_id, mode=s.mode), "cases": results}
        path = s.path(s.reports_dir) / "evaluations" / f"{state.run_id}.json"
        atomic_write(path, json.dumps(summary, ensure_ascii=False, indent=2))
        store.finish(state, "evaluated", error=f"Synthetic fixture evaluation {summary['passed']}/{len(results)}")
        report_path = write_report(state, s, store, "evaluated")
        store.attach_report(state.run_id, str(report_path))
        return {**summary, "path": str(path)}
    except BaseException:
        # Evaluation does not become a resumable daily task and never writes fixture evidence into live memory.
        store.finish(state, "evaluation_interrupted")
        raise
