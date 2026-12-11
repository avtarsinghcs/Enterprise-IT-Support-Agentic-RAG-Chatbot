"""RAG pipeline ingestion, chunking, and offline retrieval experiment tests."""
from pathlib import Path
import pytest
from app.services.ingestion import load_file, chunk_documents
from tests.evaluation.runners.experiment_runner import run_retrieval_experiments

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.rag
def test_kb_documents_load_and_chunk():
    md_path = ROOT / "data" / "sample_kb" / "company_it_handbook.md"
    docs = load_file(md_path)
    assert len(docs) >= 1
    chunks = chunk_documents(docs)
    assert len(chunks) >= 2
    assert all(c.page_content.strip() for c in chunks)


@pytest.mark.rag
def test_pdf_handbook_loads():
    pdf_path = ROOT / "uploads" / "Singh_Company_Internal_IT_Support_Handbook.pdf"
    docs = load_file(pdf_path)
    assert len(docs) >= 3
    joined = "\n".join(d.page_content for d in docs)
    assert "Bengaluru" in joined and "14 characters" in joined


@pytest.mark.rag
def test_retrieval_experiments_run_and_measure():
    res = run_retrieval_experiments()
    assert len(res["experiments"]) >= 4
    for exp in res["experiments"]:
        assert 0.0 <= exp["hit_rate"] <= 1.0
        assert 0.0 <= exp["mrr"] <= 1.0
        assert 0.0 <= exp["ndcg_at_k"] <= 1.0
