"""Ragas RAG Evaluator: deterministic IR metrics (Recall@K, MRR, NDCG@K, Hit Rate)
plus Ragas generation & retrieval metrics (Faithfulness, Answer Relevancy, Context Precision/Recall)."""
import asyncio
import logging
from langchain_openai import ChatOpenAI
from app.core.config import get_settings
from app.rag.vectorstore import get_embeddings
from tests.evaluation.evaluators.custom_metrics import (
    hit_rate_at_k,
    mean_reciprocal_rank,
    ndcg_at_k,
    recall_at_k,
)

logger = logging.getLogger(__name__)


def compute_retrieval_ir_metrics(
    retrieved_doc_names: list[str],
    expected_doc_names: list[str],
    k: int = 4,
) -> dict[str, float]:
    return {
        "recall_at_k": recall_at_k(retrieved_doc_names, expected_doc_names, k=k),
        "mrr": mean_reciprocal_rank(retrieved_doc_names, expected_doc_names),
        "ndcg_at_k": ndcg_at_k(retrieved_doc_names, expected_doc_names, k=k),
        "hit_rate": hit_rate_at_k(retrieved_doc_names, expected_doc_names, k=k),
    }


def evaluate_with_ragas(
    question: str,
    answer: str,
    retrieved_contexts: list[str],
    retrieved_doc_names: list[str],
    expected_doc_names: list[str],
    reference_answer: str = "",
    k: int = 4,
    use_llm_judge: bool = True,
) -> dict:
    """Evaluate a RAG turn using deterministic IR metrics + Ragas LLM metrics."""
    ir = compute_retrieval_ir_metrics(retrieved_doc_names, expected_doc_names, k=k)
    ragas_scores: dict[str, float | None] = {
        "faithfulness": None,
        "answer_relevancy": None,
        "context_precision": None,
        "context_recall": None,
        "answer_correctness": None,
    }
    errors: list[str] = []

    if use_llm_judge and retrieved_contexts and answer:
        try:
            from ragas import SingleTurnSample
            from ragas.llms import LangchainLLMWrapper
            from ragas.embeddings import LangchainEmbeddingsWrapper
            from ragas.metrics import (
                Faithfulness,
                ResponseRelevancy,
                LLMContextPrecisionWithoutReference,
                LLMContextRecall,
            )

            settings = get_settings()
            lc_llm = ChatOpenAI(
                model=settings.groq_fast_model,
                temperature=0,
                api_key=settings.groq_api_key,
                base_url="https://api.groq.com/openai/v1",
                max_retries=2,
            )
            evaluator_llm = LangchainLLMWrapper(lc_llm)
            evaluator_emb = LangchainEmbeddingsWrapper(get_embeddings())

            sample = SingleTurnSample(
                user_input=question,
                response=answer,
                retrieved_contexts=retrieved_contexts,
                reference=reference_answer or None,
            )

            metric_specs = [
                ("faithfulness", Faithfulness(llm=evaluator_llm)),
                # strictness=1 prevents n>1 generation requests rejected by Groq's OpenAI-compatible endpoint
                ("answer_relevancy", ResponseRelevancy(llm=evaluator_llm, embeddings=evaluator_emb, strictness=1)),
                ("context_precision", LLMContextPrecisionWithoutReference(llm=evaluator_llm)),
            ]
            if reference_answer:
                metric_specs.append(("context_recall", LLMContextRecall(llm=evaluator_llm)))

            async def _run_all():
                for name, m in metric_specs:
                    try:
                        val = await m.single_turn_ascore(sample)
                        if val is not None and val == val:  # exclude NaN
                            ragas_scores[name] = round(float(val), 4)
                    except Exception as exc:
                        errors.append(f"{name}: {str(exc)[:120]}")

            asyncio.run(_run_all())
        except Exception as exc:
            errors.append(f"ragas_init: {str(exc)[:120]}")

    return {
        "framework": "ragas",
        "ir_metrics": ir,
        "ragas_scores": ragas_scores,
        "errors": errors,
    }
