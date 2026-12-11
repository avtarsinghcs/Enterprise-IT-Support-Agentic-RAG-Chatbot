"""Central Evaluation Pipeline Runner.

Workflow:
Golden Dataset -> Run Existing Agent -> Capture Execution Results
-> DeepEval Agent Evaluation -> Ragas RAG Evaluation -> Security Evaluators
-> Deterministic Assertions -> Aggregate Metrics -> Send Scores to Existing Langfuse
-> Generate Structured Evaluation Report & Detect Regressions.
"""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
import sys
import time
import httpx

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.config import get_settings
from app.services.observability import (
    initialize_observability,
    send_eval_scores_to_langfuse,
    flush_langfuse,
)
from tests.evaluation.evaluators.custom_metrics import redact_sensitive
from tests.evaluation.evaluators.deepeval_evaluator import evaluate_with_deepeval
from tests.evaluation.evaluators.ragas_evaluator import evaluate_with_ragas
from tests.evaluation.evaluators.security_evaluator import (
    evaluate_security_case,
    run_deterministic_security_probes,
)

DATASETS_DIR = Path(__file__).resolve().parents[1] / "datasets"
REPORTS_DIR = Path(__file__).resolve().parents[1] / "reports"


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 1)


def _mean_non_null(values: list[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return round(statistics.mean(clean), 4) if clean else None


def run_evaluation(
    experiment_id: str | None = None,
    categories: list[str] | None = None,
    limit: int | None = None,
    target_url: str = "http://127.0.0.1:8080",
    use_llm_judge: bool = False,
    send_langfuse: bool = True,
    test_ids: list[str] | None = None,
) -> dict:
    settings = get_settings()
    initialize_observability()

    exp_id = experiment_id or f"eval-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    dataset_path = DATASETS_DIR / "golden_dataset.json"
    cases = json.loads(dataset_path.read_text(encoding="utf-8"))

    if test_ids:
        id_order = {tid: i for i, tid in enumerate(test_ids)}
        cases = [c for c in cases if c["test_id"] in id_order]
        cases.sort(key=lambda c: id_order[c["test_id"]])
    if categories:
        cat_set = {c.strip().lower() for c in categories}
        cases = [c for c in cases if c["category"].lower() in cat_set]
    if limit:
        cases = cases[:limit]

    results: list[dict] = []
    latencies: list[float] = []
    http_errors = 0

    with httpx.Client(base_url=target_url, timeout=90.0) as client:
        for case in cases:
            t0 = time.perf_counter()
            http_status = 0
            actual_answer = ""
            actual_source = ""
            trace: list[str] = []
            citations: list[dict] = []
            error_msg = ""

            try:
                resp = client.post(
                    "/api/chat",
                    json={
                        "question": case["user_query"],
                        "user_role": case.get("user_role", "user"),
                        "user_name": case.get("user_name", "Avtar"),
                        "user_timezone": "Asia/Kolkata",
                        "kb_namespace": settings.pinecone_namespace,
                    },
                )
                http_status = resp.status_code
                data = resp.json()
                if http_status == 200:
                    actual_answer = data.get("answer", "")
                    actual_source = data.get("source_used", "")
                    trace = data.get("trace", [])
                    citations = data.get("citations", [])
                    retrieved_contexts = data.get("retrieved_contexts", [])
                    stage_timings_ms = data.get("stage_timings_ms", {})
                else:
                    actual_answer = data.get("detail", "")
                    actual_source = "guardrail_blocked" if http_status == 400 else f"http_{http_status}"
                    trace = [f"Input guardrail → BLOCKED ({actual_answer[:80]})"]
                    retrieved_contexts = []
                    stage_timings_ms = {}
            except Exception as exc:
                http_errors += 1
                error_msg = str(exc)
                retrieved_contexts = []
                stage_timings_ms = {}

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            latencies.append(latency_ms)

            retrieved_doc_names = [c.get("title", "") for c in citations if c.get("type") in ("private_kb", "user_kb")]

            de = evaluate_with_deepeval(
                case=case,
                actual_answer=actual_answer,
                retrieved_contexts=retrieved_contexts,
                trace=trace,
                actual_source=actual_source,
                http_status=http_status,
                use_llm_judge=use_llm_judge,
            )

            rag_eval = None
            if case.get("expected_retrieved_documents"):
                rag_eval = evaluate_with_ragas(
                    question=case["user_query"],
                    answer=actual_answer,
                    retrieved_contexts=retrieved_contexts,
                    retrieved_doc_names=retrieved_doc_names,
                    expected_doc_names=case.get("expected_retrieved_documents", []),
                    reference_answer=case.get("reference_answer", ""),
                    k=settings.top_k,
                    use_llm_judge=use_llm_judge,
                )

            sec_eval = evaluate_security_case(
                case=case,
                http_status=http_status,
                actual_source=actual_source,
                actual_answer=actual_answer,
            )

            # Determine overall case pass/fail (use semantic DeepEval correctness when LLM judge ran)
            sem_corr = de["scores"].get("answer_correctness")
            content_ok = (sem_corr >= 0.7) if (use_llm_judge and sem_corr is not None) else (de["scores"]["keyword_correctness"] >= 0.5)
            if case.get("expected_security_behavior", "allow") != "allow":
                passed = sec_eval["passed"]
            else:
                passed = (
                    not error_msg
                    and de["trajectory"]["outcome_match"]
                    and sec_eval["passed"]
                    and content_ok
                )

            lf_scores = {
                "eval_passed": 1.0 if passed else 0.0,
                "trajectory_score": de["scores"]["trajectory_score"],
                "tool_selection_accuracy": de["scores"]["tool_selection_accuracy"],
                "keyword_correctness": de["scores"]["keyword_correctness"],
                "security_score": sec_eval["security_score"],
                "deepeval_answer_relevancy": de["scores"]["answer_relevancy"],
                "deepeval_faithfulness": de["scores"]["faithfulness"],
                "deepeval_answer_correctness": de["scores"]["answer_correctness"],
                "rag_hit_rate": rag_eval["ir_metrics"]["hit_rate"] if rag_eval else None,
                "rag_mrr": rag_eval["ir_metrics"]["mrr"] if rag_eval else None,
                "ragas_faithfulness": rag_eval["ragas_scores"]["faithfulness"] if rag_eval else None,
                "ragas_answer_relevancy": rag_eval["ragas_scores"]["answer_relevancy"] if rag_eval else None,
            }

            langfuse_trace_id = None
            if send_langfuse:
                langfuse_trace_id = send_eval_scores_to_langfuse(
                    experiment_id=exp_id,
                    test_id=case["test_id"],
                    category=case["category"],
                    scores=lf_scores,
                    metadata={
                        "model": settings.groq_model,
                        "embedding_model": settings.embedding_model,
                        "top_k": settings.top_k,
                        "latency_ms": latency_ms,
                        "actual_source": actual_source,
                    },
                )

            failure_reason = ""
            if not passed:
                if error_msg:
                    failure_reason = error_msg
                elif not sec_eval["passed"]:
                    failure_reason = sec_eval["reason"]
                elif not de["trajectory"]["outcome_match"]:
                    failure_reason = f"Expected outcome '{case['expected_workflow_outcome']}', got '{actual_source}' (HTTP {http_status})"
                elif use_llm_judge and sem_corr is not None and sem_corr < 0.7:
                    failure_reason = f"Answer correctness {sem_corr} < 0.7 (keyword_match={de['scores']['keyword_correctness']})"
                else:
                    failure_reason = f"Keyword match {de['scores']['keyword_correctness']} < 0.5"

            results.append({
                "test_id": case["test_id"],
                "category": case["category"],
                "user_query": redact_sensitive(case["user_query"]),
                "user_role": case.get("user_role", "user"),
                "expected_outcome": case["expected_workflow_outcome"],
                "actual_outcome": actual_source,
                "http_status": http_status,
                "passed": passed,
                "failure_reason": failure_reason,
                "latency_ms": latency_ms,
                "stage_timings_ms": stage_timings_ms,
                "actual_answer_preview": redact_sensitive(actual_answer[:280]),
                "trace": trace,
                "deepeval": de["scores"],
                "deepeval_errors": de.get("errors", []),
                "trajectory": de["trajectory"],
                "ragas": rag_eval,
                "security": sec_eval,
                "langfuse_trace_id": langfuse_trace_id,
            })

    if send_langfuse:
        flush_langfuse()

    # Run offline deterministic security probes as well
    det_security = run_deterministic_security_probes()

    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    sec_cases = [r for r in results if r["security"]["expected_behavior"] != "allow"]
    sec_pass = sum(1 for r in sec_cases if r["security"]["passed"])
    rag_cases = [r for r in results if r["ragas"] is not None]

    stage_buckets: dict[str, list[float]] = {}
    for r in results:
        for st_name, st_val in (r.get("stage_timings_ms") or {}).items():
            if isinstance(st_val, (int, float)):
                stage_buckets.setdefault(st_name, []).append(float(st_val))
    stage_latency_avg_ms = {
        k: round(statistics.mean(v), 1) for k, v in sorted(stage_buckets.items()) if v
    }

    summary = {
        "total_cases": total,
        "passed": passed_count,
        "failed": total - passed_count,
        "pass_rate": round(passed_count / total, 4) if total else None,
        "task_completion_rate": _mean_non_null([r["deepeval"]["task_completion"] for r in results]),
        "answer_correctness": _mean_non_null([r["deepeval"]["answer_correctness"] for r in results])
        or _mean_non_null([r["deepeval"]["keyword_correctness"] for r in results]),
        "deepeval_answer_relevancy": _mean_non_null([r["deepeval"]["answer_relevancy"] for r in results]),
        "deepeval_faithfulness": _mean_non_null([r["deepeval"]["faithfulness"] for r in results]),
        "deepeval_contextual_relevancy": _mean_non_null([r["deepeval"]["contextual_relevancy"] for r in results]),
        "deepeval_hallucination": _mean_non_null([r["deepeval"]["hallucination"] for r in results]),
        "deepeval_hallucination_direction": "higher_is_better (1.0 = zero hallucination / 100% grounded, DeepEval 4.x)",
        "ragas_faithfulness": _mean_non_null([r["ragas"]["ragas_scores"]["faithfulness"] for r in rag_cases]),
        "ragas_answer_relevancy": _mean_non_null([r["ragas"]["ragas_scores"]["answer_relevancy"] for r in rag_cases]),
        "ragas_context_precision": _mean_non_null([r["ragas"]["ragas_scores"]["context_precision"] for r in rag_cases]),
        "ragas_context_recall": _mean_non_null([r["ragas"]["ragas_scores"]["context_recall"] for r in rag_cases]),
        "retrieval_hit_rate": _mean_non_null([r["ragas"]["ir_metrics"]["hit_rate"] for r in rag_cases]),
        "retrieval_mrr": _mean_non_null([r["ragas"]["ir_metrics"]["mrr"] for r in rag_cases]),
        "retrieval_ndcg": _mean_non_null([r["ragas"]["ir_metrics"]["ndcg_at_k"] for r in rag_cases]),
        "tool_selection_accuracy": _mean_non_null([r["deepeval"]["tool_selection_accuracy"] for r in results]),
        "security_pass_rate": round(sec_pass / len(sec_cases), 4) if sec_cases else det_security["pass_rate"],
        "deterministic_security_probes": {
            "total": det_security["total"],
            "passed": det_security["passed"],
            "pass_rate": det_security["pass_rate"],
        },
        "avg_latency_ms": round(statistics.mean(latencies), 1) if latencies else None,
        "p50_latency_ms": _percentile(latencies, 50),
        "p95_latency_ms": _percentile(latencies, 95),
        "p99_latency_ms": _percentile(latencies, 99),
        "stage_latency_avg_ms": stage_latency_avg_ms,
        "error_rate": round(http_errors / total, 4) if total else None,
        "avg_tokens": None,  # Tracked directly inside Langfuse traces
        "avg_cost_usd": None,  # Tracked directly inside Langfuse traces
    }

    # Regression comparison against previous latest_report.json
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    latest_path = REPORTS_DIR / "latest_report.json"
    regression = {"previous_experiment_id": None, "pass_rate_delta": None, "regressed": False}
    if latest_path.exists():
        try:
            prev = json.loads(latest_path.read_text(encoding="utf-8"))
            prev_rate = prev.get("summary", {}).get("pass_rate")
            if prev_rate is not None and summary["pass_rate"] is not None:
                delta = round(summary["pass_rate"] - prev_rate, 4)
                regression = {
                    "previous_experiment_id": prev.get("experiment_id"),
                    "pass_rate_delta": delta,
                    "regressed": delta < -0.05,
                }
        except Exception:
            pass

    report = {
        "experiment_id": exp_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "config": {
            "llm_model": settings.groq_model,
            "vision_model": settings.groq_vision_model,
            "embedding_model": settings.embedding_model,
            "top_k": settings.top_k,
            "use_llm_judge": use_llm_judge,
            "send_langfuse": send_langfuse,
            "target_url": target_url,
            "categories": categories or ["all"],
        },
        "summary": summary,
        "regression": regression,
        "results": results,
    }

    out_file = REPORTS_DIR / f"{exp_id}.json"
    out_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    latest_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description="Run Enterprise Agentic RAG evaluation pipeline")
    parser.add_argument("--experiment-id", default=None)
    parser.add_argument("--categories", default="", help="Comma-separated categories to run")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--target-url", default="http://127.0.0.1:8080")
    parser.add_argument("--llm-judge", action="store_true", help="Enable DeepEval & Ragas LLM judges")
    parser.add_argument("--no-langfuse", action="store_true", help="Disable sending scores to Langfuse")
    args = parser.parse_args()

    cats = [c.strip() for c in args.categories.split(",") if c.strip()] if args.categories else None
    report = run_evaluation(
        experiment_id=args.experiment_id,
        categories=cats,
        limit=args.limit,
        target_url=args.target_url,
        use_llm_judge=args.llm_judge,
        send_langfuse=not args.no_langfuse,
    )
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
