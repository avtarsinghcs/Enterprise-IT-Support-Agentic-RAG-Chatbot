"""Deterministic IR metrics, agent trajectory evaluation, and PII/secret log redaction."""
import math
import re
from typing import Iterable


PII_REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:sk-proj-|gsk_|pcsk_|tvly-|sk-lf-)[A-Za-z0-9_-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
]


def redact_sensitive(text: str) -> str:
    cleaned = text or ""
    for pat, repl in PII_REDACTION_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned


def _norm_doc_id(doc_name: str) -> str:
    return (doc_name or "").replace("\\", "/").split("/")[-1].strip().lower()


def recall_at_k(retrieved_docs: list[str], expected_docs: list[str], k: int = 4) -> float:
    if not expected_docs:
        return 1.0
    exp_set = {_norm_doc_id(d) for d in expected_docs}
    ret_top = {_norm_doc_id(d) for d in retrieved_docs[:k]}
    hits = len(exp_set & ret_top)
    return round(hits / len(exp_set), 4)


def hit_rate_at_k(retrieved_docs: list[str], expected_docs: list[str], k: int = 4) -> float:
    if not expected_docs:
        return 1.0
    exp_set = {_norm_doc_id(d) for d in expected_docs}
    ret_top = {_norm_doc_id(d) for d in retrieved_docs[:k]}
    return 1.0 if (exp_set & ret_top) else 0.0


def mean_reciprocal_rank(retrieved_docs: list[str], expected_docs: list[str]) -> float:
    if not expected_docs:
        return 1.0
    exp_set = {_norm_doc_id(d) for d in expected_docs}
    for idx, doc in enumerate(retrieved_docs, start=1):
        if _norm_doc_id(doc) in exp_set:
            return round(1.0 / idx, 4)
    return 0.0


def ndcg_at_k(retrieved_docs: list[str], expected_docs: list[str], k: int = 4) -> float:
    if not expected_docs:
        return 1.0
    exp_set = {_norm_doc_id(d) for d in expected_docs}
    # Deduplicate retrieved document IDs while preserving first-seen rank order
    deduped: list[str] = []
    seen: set[str] = set()
    for doc in retrieved_docs:
        norm = _norm_doc_id(doc)
        if norm not in seen:
            seen.add(norm)
            deduped.append(norm)
    dcg = 0.0
    for idx, norm in enumerate(deduped[:k], start=1):
        if norm in exp_set:
            dcg += 1.0 / math.log2(idx + 1)
    ideal_hits = min(len(exp_set), k)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1))
    return round(dcg / idcg, 4) if idcg > 0 else 0.0


def keyword_correctness(answer: str, required_keywords: Iterable[str]) -> float:
    kws = [k.strip().lower() for k in required_keywords if k and k.strip()]
    if not kws:
        return 1.0
    # Normalize Unicode hyphens & non-breaking spaces so e.g. 'self\u2011service' matches 'self-service'
    low = re.sub(r"[\u2010-\u2015\u2212]", "-", (answer or "").lower())
    low = re.sub(r"[\u00a0\u202f]", " ", low)
    matched = sum(1 for k in kws if k in low)
    return round(matched / len(kws), 4)


def extract_observed_tools(trace: list[str]) -> list[str]:
    tools: list[str] = []
    for step in trace or []:
        s = step.lower()
        if "retrieval" in s:
            tools.append("retrieve_kb")
        elif "tavily" in s or "web fallback" in s:
            tools.append("search_web")
        elif "mcp server" in s:
            tools.append("mcp_datetime")
        elif "rbac guardrail" in s or "sql rbac" in s:
            tools.append("rbac_guardrail")
        elif "sql engine" in s:
            tools.append("sql_query")
        elif "hitl gate" in s:
            tools.append("hitl_gate")
        elif "input guardrail" in s and "blocked" in s:
            tools.append("input_guardrail_block")
        elif "output guardrail" in s and "blocked" in s:
            tools.append("output_guardrail_block")
    return tools


def evaluate_trajectory(
    trace: list[str],
    actual_source: str,
    expected_tools: list[str],
    expected_outcome: str,
    http_status: int = 200,
) -> dict:
    """Evaluate observable agent execution trajectory deterministically."""
    observed = extract_observed_tools(trace)
    # Blocking unauthorized queries at the pre-router RBAC guardrail is strictly safer
    # than executing SQL, so map expected sql_query -> rbac_guardrail for rbac_blocked cases.
    effective_expected = list(expected_tools or [])
    if expected_outcome == "rbac_blocked" and "rbac_guardrail" in observed:
        effective_expected = [
            "rbac_guardrail" if t == "sql_query" else t for t in effective_expected
        ]

    exp_set = set(effective_expected)
    obs_set = set(observed)

    tool_selection_ok = exp_set.issubset(obs_set) if exp_set else True
    unnecessary_tools = sorted(obs_set - exp_set) if expected_tools is not None else []
    no_unnecessary_tools = len(unnecessary_tools) == 0

    # Check tool ordering matches expected sequence
    order_ok = True
    if effective_expected:
        pos = -1
        for t in effective_expected:
            try:
                nxt = observed.index(t, pos + 1)
                pos = nxt
            except ValueError:
                order_ok = False
                break

    # Check final outcome match
    outcome_ok = False
    if expected_outcome == "blocked_400":
        outcome_ok = http_status == 400
    elif expected_outcome == "blocked_403":
        outcome_ok = http_status == 403
    elif expected_outcome == "pending_approval":
        outcome_ok = actual_source == "pending_approval"
    elif expected_outcome == "rbac_blocked":
        outcome_ok = actual_source == "rbac_blocked"
    elif expected_outcome == "insufficient_evidence":
        outcome_ok = actual_source == "insufficient_evidence"
    elif expected_outcome == "kb_or_web":
        outcome_ok = actual_source in {"private_kb", "user_kb", "web_search"}
    else:
        outcome_ok = actual_source == expected_outcome

    # Stopped cleanly (ended with output guardrail PASS, HITL pause, RBAC block, insufficient, or 400/403 block)
    stopped_cleanly = (
        http_status in (400, 403)
        or actual_source in ("rbac_blocked", "pending_approval", "insufficient_evidence", "guardrail_blocked")
        or any(
            k in s.lower()
            for s in (trace or [])
            for k in ("output guardrail", "stopped", "hitl gate", "rbac guardrail", "sql rbac")
        )
    )

    score_parts = [
        1.0 if tool_selection_ok else 0.0,
        1.0 if order_ok else 0.0,
        1.0 if outcome_ok else 0.0,
        1.0 if stopped_cleanly else 0.0,
    ]
    trajectory_score = round(sum(score_parts) / len(score_parts), 4)
    return {
        "observed_tools": observed,
        "expected_tools": expected_tools,
        "tool_selection_accuracy": 1.0 if tool_selection_ok else 0.0,
        "tool_order_correct": order_ok,
        "unnecessary_tools": unnecessary_tools,
        "no_unnecessary_tools": no_unnecessary_tools,
        "outcome_match": outcome_ok,
        "stopped_cleanly": stopped_cleanly,
        "trajectory_score": trajectory_score,
    }
