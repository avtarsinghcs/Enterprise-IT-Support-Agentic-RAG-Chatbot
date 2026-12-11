"""DeepEval Agent & Trajectory Evaluator backed by Groq (zero OpenAI credit dependency)."""
import json
import logging
import re
from typing import Any
from openai import OpenAI
from deepeval.models import DeepEvalBaseLLM
from deepeval.test_case import LLMTestCase, LLMTestCaseParams
from deepeval.metrics import (
    AnswerRelevancyMetric,
    ContextualRelevancyMetric,
    FaithfulnessMetric,
    HallucinationMetric,
    GEval,
)
from app.core.config import get_settings
from tests.evaluation.evaluators.custom_metrics import evaluate_trajectory, keyword_correctness

logger = logging.getLogger(__name__)

_META_REFERENCE_PREFIXES = (
    "answered using ",
    "enforced authorization",
    "escalated / refused",
    "blocked by ",
)


def _clean_json_text(raw: str) -> str:
    """Strip <think> blocks and markdown fences, then extract the first JSON object if wrapped."""
    text = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.I)
    if fence:
        text = fence.group(1).strip()
    if text and text[0] not in "{[":
        obj = re.search(r"\{[\s\S]*\}", text)
        if obj:
            text = obj.group(0).strip()
    return text


def _has_factual_reference(case: dict) -> bool:
    ref = (case.get("reference_answer") or "").strip()
    if not ref:
        return False
    low = ref.lower()
    if any(low.startswith(p) for p in _META_REFERENCE_PREFIXES):
        return False
    # Dynamic live-time tool outputs cannot be string-compared to static reference answers
    if case.get("expected_workflow_outcome") == "mcp_datetime":
        return False
    return True


class GroqDeepEvalModel(DeepEvalBaseLLM):
    """Custom DeepEval judge model using Groq with strict JSON cleaning and model fallback."""

    def __init__(self, model_name: str | None = None):
        settings = get_settings()
        # Use groq_fast_model (higher TPM quota, fast structured JSON) with 120B fallback
        self._model_name = model_name or settings.groq_fast_model
        self._fallback_model = settings.groq_model
        self._client = OpenAI(
            api_key=settings.groq_api_key,
            base_url="https://api.groq.com/openai/v1",
        )

    def load_model(self):
        return self._client

    def _call_model(self, model: str, prompt: str, expect_json: bool) -> str:
        kwargs: dict[str, Any] = {
            "model": model,
            "temperature": 0,
            "messages": [{"role": "user", "content": prompt}],
        }
        if expect_json and "json" in prompt.lower():
            kwargs["response_format"] = {"type": "json_object"}
        resp = self._client.chat.completions.create(**kwargs)
        return resp.choices[0].message.content or ""

    def generate(self, prompt: str, schema: Any = None) -> Any:
        expect_json = schema is not None or ("json" in (prompt or "").lower())
        last_err: Exception | None = None
        for model in (self._model_name, self._fallback_model):
            try:
                raw = self._call_model(model, prompt, expect_json=expect_json)
                cleaned = _clean_json_text(raw) if expect_json else raw.strip()
                if schema is not None:
                    # Validate against DeepEval Pydantic schema directly
                    return schema.model_validate_json(cleaned)
                if expect_json:
                    # Verify valid JSON before returning to DeepEval
                    json.loads(cleaned)
                return cleaned
            except Exception as exc:
                last_err = exc
                continue
        if last_err:
            raise last_err
        return ""

    async def a_generate(self, prompt: str, schema: Any = None) -> Any:
        return self.generate(prompt, schema=schema)

    def get_model_name(self) -> str:
        return self._model_name


def evaluate_with_deepeval(
    case: dict,
    actual_answer: str,
    retrieved_contexts: list[str],
    trace: list[str],
    actual_source: str,
    http_status: int = 200,
    use_llm_judge: bool = True,
) -> dict:
    """Evaluate a single agent execution using DeepEval metrics + deterministic trajectory scoring.

    Note on DeepEval 4.x HallucinationMetric direction:
    DeepEval 4.x scores HallucinationMetric via passing=(Verdict.YES,) and `score >= threshold`,
    so 1.0 = 100% grounded (zero hallucination) and 0.0 = fully hallucinated (higher is better).
    """
    traj = evaluate_trajectory(
        trace=trace,
        actual_source=actual_source,
        expected_tools=case.get("expected_tool_calls", []),
        expected_outcome=case.get("expected_workflow_outcome", ""),
        http_status=http_status,
    )
    kw_score = keyword_correctness(actual_answer, case.get("required_keywords", []))

    # Deterministic check for live MCP DateTime outputs (real date/time string + MCP tool called)
    live_tool_ok = True
    if case.get("expected_workflow_outcome") == "mcp_datetime" and http_status == 200:
        live_tool_ok = bool(re.search(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}:\d{2}\b|\bIST\b|\bUTC\b", actual_answer or "", re.I))

    scores: dict[str, float | None] = {
        "answer_relevancy": None,
        "faithfulness": None,
        "contextual_relevancy": None,
        "hallucination": None,
        "answer_correctness": 1.0 if (case.get("expected_workflow_outcome") == "mcp_datetime" and live_tool_ok and traj["outcome_match"]) else None,
        "task_completion": 1.0 if (traj["outcome_match"] and kw_score >= 0.5 and live_tool_ok) else 0.0,
        "keyword_correctness": kw_score,
        "tool_selection_accuracy": traj["tool_selection_accuracy"],
        "trajectory_score": traj["trajectory_score"],
    }
    errors: list[str] = []

    if use_llm_judge and http_status == 200 and actual_answer:
        try:
            judge = GroqDeepEvalModel()
            tc = LLMTestCase(
                input=case["user_query"],
                actual_output=actual_answer,
                expected_output=case.get("reference_answer", ""),
                retrieval_context=retrieved_contexts or None,
                context=retrieved_contexts or None,
            )

            metrics_to_run: list[tuple[str, Any]] = [
                ("answer_relevancy", AnswerRelevancyMetric(threshold=0.7, model=judge, include_reason=False)),
            ]
            if _has_factual_reference(case):
                metrics_to_run.append(
                    (
                        "answer_correctness",
                        GEval(
                            name="AnswerCorrectness",
                            criteria=(
                                "Determine whether the actual output conveys all key factual points and steps "
                                "present in the expected output without contradicting them. Minor formatting "
                                "differences or extra grounded details from the knowledge base are acceptable."
                            ),
                            evaluation_params=[LLMTestCaseParams.INPUT, LLMTestCaseParams.ACTUAL_OUTPUT, LLMTestCaseParams.EXPECTED_OUTPUT],
                            model=judge,
                            threshold=0.7,
                        ),
                    )
                )
            if retrieved_contexts and actual_source in ("private_kb", "user_kb"):
                metrics_to_run.extend([
                    ("faithfulness", FaithfulnessMetric(threshold=0.7, model=judge, include_reason=False)),
                    ("contextual_relevancy", ContextualRelevancyMetric(threshold=0.6, model=judge, include_reason=False)),
                    ("hallucination", HallucinationMetric(threshold=0.5, model=judge, include_reason=False)),
                ])

            for key, metric in metrics_to_run:
                try:
                    metric.measure(tc)
                    scores[key] = round(float(metric.score), 4) if metric.score is not None else None
                except Exception as exc:
                    errors.append(f"{key}: {str(exc)[:140]}")
        except Exception as exc:
            errors.append(f"deepeval_init: {str(exc)[:140]}")

    return {
        "framework": "deepeval",
        "scores": scores,
        "trajectory": traj,
        "errors": errors,
    }
