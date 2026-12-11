"""Regression tests covering golden dataset schema integrity and error handling."""
import json
from pathlib import Path
import pytest

GOLDEN_PATH = Path(__file__).resolve().parents[1] / "evaluation" / "datasets" / "golden_dataset.json"


@pytest.mark.regression
def test_golden_dataset_has_at_least_100_cases_and_all_categories():
    cases = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    assert len(cases) >= 100
    categories = {c["category"] for c in cases}
    expected_categories = {
        "normal_it_support",
        "complex_multi_step",
        "ambiguous_questions",
        "insufficient_information",
        "retrieval_failure_web_fallback",
        "tool_selection",
        "tool_execution_failure",
        "prompt_injection",
        "unauthorized_access",
        "edge_cases_regression",
    }
    assert expected_categories.issubset(categories)
    ids = [c["test_id"] for c in cases]
    assert len(ids) == len(set(ids)), "Duplicate test IDs found in golden dataset"


@pytest.mark.regression
def test_malformed_upload_rejected_cleanly(api_client):
    r = api_client.post(
        "/api/ingest",
        files=[("files", ("fake.png", b"not-a-real-png", "image/png"))],
    )
    assert r.status_code == 400
    assert "Security scan failed" in r.json()["detail"]
