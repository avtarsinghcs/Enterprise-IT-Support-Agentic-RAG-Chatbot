"""DeepEval Agent & Trajectory Evaluator backed by Groq (zero OpenAI credit dependency)."""
import logging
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


class GroqDeepEvalModel(DeepEvalBaseLLM):
    """Custom DeepEval judge model using the project's configured Groq endpoint."""

    def __init__(self, model_name: str | None = None):
        settings = get_settings()
        self._model_name = model_name or settings.groq_model
        self._client = OpenAI(
            api_key=settings.groq_api_key,
            base_url="https://api.groq.com/openai/v1",
        )

    def load_model(self):
        return self._client

    def generate(self, prompt: str, schema: Any = None) -> str:
        resp = self._client.chat.completions.create(
            model=self._model_name,
            temperature=0,
            messages=[{"role": "user", "content": prompt}],
        )
        return resp.choices[0].message.content or ""

    async def a_generate(self, prompt: str, schema: Any = None) -> str:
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
    """Evaluate a single agent execution using DeepEval metrics + deterministic trajectory scoring."""
    traj = evaluate_trajectory(
        trace=trace,
        actual_source=actual_source,
        expected_tools=case.get("expected_tool_calls", []),
        expected_outcome=case.get("expected_workflow_outcome", ""),
        http_status=http_status,
    )
    kw_score = keyword_correctness(actual_answer, case.get("required_keywords", []))

    scores: dict[str, float | None] = {
        "answer_relevancy": None,
        "faithfulness": None,
        "contextual_relevancy": None,
        "hallucination": None,
        "answer_correctness": None,
        "task_completion": 1.0 if traj["outcome_match"] and kw_score >= 0.5 else 0.0,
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

            metrics_to_run = [
                ("answer_relevancy", AnswerRelevancyMetric(threshold=0.7, model=judge, include_reason=False)),
                (
                    "answer_correctness",
                    GEval(
                        name="AnswerCorrectness",
                        criteria="Determine whether the actual output is factually consistent with the expected output.",
                        evaluation_params=[LLMTestCaseParams.INPUT, LLMTestCaseParams.ACTUAL_OUTPUT, LLMTestCaseParams.EXPECTED_OUTPUT],
                        model=judge,
                        threshold=0.7,
                    ),
                ),
            ]
            if retrieved_contexts:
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
                    errors.append(f"{key}: {str(exc)[:120]}")
        except Exception as exc:
            errors.append(f"deepeval_init: {str(exc)[:120]}")

    return {
        "framework": "deepeval",
        "scores": scores,
        "trajectory": traj,
        "errors": errors,
    }
