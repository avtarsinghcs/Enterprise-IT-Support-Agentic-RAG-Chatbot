"""Lightweight privacy-first observability: per-node latency spans, metrics, and audit summaries."""
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import logging
import os
import time
import uuid
from app.services.audit import get_connection

log = logging.getLogger(__name__)
current_request_id: ContextVar[str] = ContextVar("current_request_id", default="")


def initialize_observability() -> None:
    """Optional external telemetry hook (e.g. Rius) plus local SQLite span recording."""
    if os.getenv("RIUS_API_KEY") and os.getenv("RIUS_DISABLED", "false").lower() not in ("1", "true", "yes"):
        try:
            import rius  # type: ignore
            rius.init(service_name=os.getenv("RIUS_SERVICE_NAME", "enterprise-it-rag"), capture_content=False)
            log.info("External Rius observability enabled")
        except Exception:
            log.warning("Rius package not installed; using local SQLite observability")
    else:
        log.info("Local SQLite observability active (privacy-first, no external telemetry)")


def new_request_id() -> str:
    req_id = str(uuid.uuid4())[:12]
    current_request_id.set(req_id)
    return req_id


def record_span(span_name: str, duration_ms: float, status: str = "ok") -> None:
    req_id = current_request_id.get() or "untracked"
    try:
        con = get_connection()
        con.execute(
            "INSERT INTO trace_spans(created_at, request_id, span_name, duration_ms, status) VALUES (?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(), req_id, span_name, round(duration_ms, 2), status),
        )
        con.commit()
        con.close()
    except Exception:
        log.debug("Failed to record trace span %s", span_name, exc_info=True)


def trace_span(name: str):
    """Decorator to time LangGraph nodes and record privacy-safe latency spans."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            t0 = time.perf_counter()
            status = "ok"
            try:
                return fn(*args, **kwargs)
            except Exception:
                status = "error"
                raise
            finally:
                record_span(name, (time.perf_counter() - t0) * 1000.0, status)
        return wrapper
    return decorator


def get_observability_summary() -> dict:
    con = get_connection()

    total_queries = con.execute("SELECT COUNT(*) AS c FROM query_audit").fetchone()["c"]
    avg_latency = con.execute("SELECT COALESCE(AVG(latency_ms), 0) AS avg_ms FROM query_audit WHERE latency_ms > 0").fetchone()["avg_ms"]

    sources = [
        {"source": r["source_used"], "count": r["c"]}
        for r in con.execute(
            "SELECT source_used, COUNT(*) AS c FROM query_audit GROUP BY source_used ORDER BY c DESC"
        ).fetchall()
    ]

    guardrails = [
        {"action": r["action"], "count": r["c"]}
        for r in con.execute(
            """SELECT action, COUNT(*) AS c FROM audit_events
            WHERE action IN ('guardrail_input_blocked', 'guardrail_output_blocked', 'security_input_blocked')
            GROUP BY action ORDER BY c DESC"""
        ).fetchall()
    ]

    approvals = [
        {"status": r["status"], "count": r["c"]}
        for r in con.execute(
            "SELECT status, COUNT(*) AS c FROM approvals GROUP BY status"
        ).fetchall()
    ]

    feedback = [
        {"rating": r["rating"], "count": r["c"]}
        for r in con.execute(
            "SELECT rating, COUNT(*) AS c FROM feedback GROUP BY rating"
        ).fetchall()
    ]

    node_latencies = [
        {"span": r["span_name"], "avg_ms": round(r["avg_ms"], 1), "calls": r["c"]}
        for r in con.execute(
            """SELECT span_name, AVG(duration_ms) AS avg_ms, COUNT(*) AS c
            FROM trace_spans
            GROUP BY span_name
            ORDER BY avg_ms DESC"""
        ).fetchall()
    ]

    recent_spans = [
        dict(r)
        for r in con.execute(
            """SELECT created_at, request_id, span_name, duration_ms, status
            FROM trace_spans
            ORDER BY id DESC
            LIMIT 25"""
        ).fetchall()
    ]

    memory_stats = con.execute(
        "SELECT COUNT(DISTINCT conversation_id) AS conversations, COUNT(*) AS messages FROM chat_messages"
    ).fetchone()

    con.close()
    return {
        "total_queries": total_queries,
        "avg_latency_ms": round(avg_latency or 0, 1),
        "sources": sources,
        "guardrails": guardrails,
        "approvals": approvals,
        "feedback": feedback,
        "memory": {
            "conversations": memory_stats["conversations"],
            "messages": memory_stats["messages"],
        },
        "node_latencies": node_latencies,
        "recent_spans": recent_spans,
    }
