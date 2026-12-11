"""Retrieval Experiment Runner: compares chunk sizes, overlaps, top-K, hybrid vs lexical/vector-proxy,
and reranking across the real project KB documents."""
from collections import Counter
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sys

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from langchain_text_splitters import RecursiveCharacterTextSplitter
from app.services.ingestion import load_file
from tests.evaluation.evaluators.custom_metrics import (
    hit_rate_at_k,
    mean_reciprocal_rank,
    ndcg_at_k,
    recall_at_k,
)

DATASETS_DIR = Path(__file__).resolve().parents[1] / "datasets"
REPORTS_DIR = Path(__file__).resolve().parents[1] / "reports"


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _bm25_score(query_tokens: list[str], doc_tokens: list[str], avg_dl: float, idf: dict[str, float]) -> float:
    k1, b = 1.5, 0.75
    tf = Counter(doc_tokens)
    dl = max(len(doc_tokens), 1)
    score = 0.0
    for q in query_tokens:
        if q not in tf:
            continue
        f = tf[q]
        score += idf.get(q, 0.5) * (f * (k1 + 1)) / (f + k1 * (1 - b + b * dl / max(avg_dl, 1.0)))
    return score


def _tfidf_cosine(query_tokens: list[str], doc_tokens: list[str], idf: dict[str, float]) -> float:
    q_tf = Counter(query_tokens)
    d_tf = Counter(doc_tokens)
    dot = sum(q_tf[t] * d_tf[t] * (idf.get(t, 1.0) ** 2) for t in q_tf if t in d_tf)
    qn = math.sqrt(sum((q_tf[t] * idf.get(t, 1.0)) ** 2 for t in q_tf))
    dn = math.sqrt(sum((d_tf[t] * idf.get(t, 1.0)) ** 2 for t in d_tf))
    return dot / (qn * dn) if qn > 0 and dn > 0 else 0.0


def run_retrieval_experiments() -> dict:
    kb_files = [
        ROOT_DIR / "data" / "sample_kb" / "company_it_handbook.md",
        ROOT_DIR / "data" / "sample_kb" / "service_desk_runbook.md",
        ROOT_DIR / "uploads" / "Singh_Company_Internal_IT_Support_Handbook.pdf",
    ]
    raw_docs = []
    for f in kb_files:
        if f.exists():
            raw_docs.extend(load_file(f))

    rag_cases = json.loads((DATASETS_DIR / "rag_dataset.json").read_text(encoding="utf-8"))

    configs = [
        {"name": "chunk500_ov60_k4_tfidf", "chunk_size": 500, "chunk_overlap": 60, "top_k": 4, "strategy": "tfidf_vector_proxy", "rerank": False},
        {"name": "chunk900_ov120_k2_tfidf", "chunk_size": 900, "chunk_overlap": 120, "top_k": 2, "strategy": "tfidf_vector_proxy", "rerank": False},
        {"name": "chunk900_ov120_k4_tfidf_baseline", "chunk_size": 900, "chunk_overlap": 120, "top_k": 4, "strategy": "tfidf_vector_proxy", "rerank": False},
        {"name": "chunk900_ov120_k4_hybrid", "chunk_size": 900, "chunk_overlap": 120, "top_k": 4, "strategy": "hybrid_bm25_tfidf", "rerank": False},
        {"name": "chunk900_ov120_k4_hybrid_rerank", "chunk_size": 900, "chunk_overlap": 120, "top_k": 4, "strategy": "hybrid_bm25_tfidf", "rerank": True},
        {"name": "chunk1200_ov200_k6_hybrid_rerank", "chunk_size": 1200, "chunk_overlap": 200, "top_k": 6, "strategy": "hybrid_bm25_tfidf", "rerank": True},
    ]

    experiment_rows = []
    for cfg in configs:
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=cfg["chunk_size"],
            chunk_overlap=cfg["chunk_overlap"],
        )
        chunks = splitter.split_documents(raw_docs)
        tokenized = [_tokenize(c.page_content) for c in chunks]
        n_docs = max(len(tokenized), 1)
        avg_dl = sum(len(t) for t in tokenized) / n_docs
        df = Counter()
        for toks in tokenized:
            for t in set(toks):
                df[t] += 1
        idf = {t: math.log((n_docs + 1) / (c + 1)) + 1.0 for t, c in df.items()}

        recalls, mrrs, ndcgs, hits = [], [], [], []
        for case in rag_cases:
            q_toks = _tokenize(case["user_query"])
            scored = []
            for idx, toks in enumerate(tokenized):
                vec = _tfidf_cosine(q_toks, toks, idf)
                bm25 = _bm25_score(q_toks, toks, avg_dl, idf)
                score = vec if cfg["strategy"] == "tfidf_vector_proxy" else (0.5 * vec + 0.5 * (bm25 / (bm25 + 1.0)))
                if cfg["rerank"]:
                    # Boost exact keyword phrase coverage as lightweight reranker
                    exact_hits = sum(1 for qt in set(q_toks) if len(qt) > 3 and qt in toks)
                    score += 0.15 * (exact_hits / max(len(set(q_toks)), 1))
                scored.append((score, chunks[idx].metadata.get("source", "")))
            scored.sort(key=lambda x: x[0], reverse=True)
            top_sources = [src for _, src in scored[: cfg["top_k"]]]
            exp_docs = case.get("expected_retrieved_documents", [])
            recalls.append(recall_at_k(top_sources, exp_docs, k=cfg["top_k"]))
            mrrs.append(mean_reciprocal_rank(top_sources, exp_docs))
            ndcgs.append(ndcg_at_k(top_sources, exp_docs, k=cfg["top_k"]))
            hits.append(hit_rate_at_k(top_sources, exp_docs, k=cfg["top_k"]))

        experiment_rows.append({
            **cfg,
            "num_chunks": len(chunks),
            "cases_evaluated": len(rag_cases),
            "recall_at_k": round(sum(recalls) / len(recalls), 4),
            "mrr": round(sum(mrrs) / len(mrrs), 4),
            "ndcg_at_k": round(sum(ndcgs) / len(ndcgs), 4),
            "hit_rate": round(sum(hits) / len(hits), 4),
        })

    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "kb_files_evaluated": [f.name for f in kb_files if f.exists()],
        "experiments": experiment_rows,
    }
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "retrieval_experiments.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


if __name__ == "__main__":
    res = run_retrieval_experiments()
    for row in res["experiments"]:
        print(f"{row['name']}: hit_rate={row['hit_rate']} recall@k={row['recall_at_k']} mrr={row['mrr']} ndcg={row['ndcg_at_k']} chunks={row['num_chunks']}")
