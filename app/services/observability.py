"""Lightweight privacy-first observability: per-node latency spans, metrics, and audit summaries."""
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import logging
import os
import time
import uuid
from app.core.config import get_settings
from app.services.audit import get_connection

log = logging.getLogger(__name__)
current_request_id: ContextVar[str] = ContextVar("current_request_id", default="")
_langfuse_client = None
_langfuse_enabled = False


def initialize_observability() -> None:
    """Initialize Langfuse Cloud tracing (when keys are set) plus local SQLite span recording."""
    global _langfuse_client, _langfuse_enabled
    settings = get_settings()
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        try:
            os.environ.setdefault("LANGFUSE_PUBLIC_KEY", settings.langfuse_public_key)
            os.environ.setdefault("LANGFUSE_SECRET_KEY", settings.langfuse_secret_key)
            os.environ.setdefault("LANGFUSE_BASE_URL", settings.langfuse_base_url)
            os.environ.setdefault("LANGFUSE_HOST", settings.langfuse_base_url)
            from langfuse import Langfuse

            _langfuse_client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                base_url=settings.langfuse_base_url,
            )
            _langfuse_enabled = True
            log.info("Langfuse observability enabled (%s)", settings.langfuse_base_url)
        except Exception:
            log.exception("Langfuse initialization failed; falling back to local SQLite observability")
            _langfuse_enabled = False
    else:
        log.info("Local SQLite observability active (Langfuse keys not set)")


def get_langfuse_handler():
    """Return a Langfuse LangChain/LangGraph CallbackHandler if Langfuse is enabled."""
    if not _langfuse_enabled:
        return None
    try:
        from langfuse.langchain import CallbackHandler
        return CallbackHandler()
    except Exception:
        log.warning("Could not create Langfuse CallbackHandler", exc_info=True)
        return None


def flush_langfuse() -> None:
    if _langfuse_client is not None:
        try:
            _langfuse_client.flush()
        except Exception:
            log.debug("Langfuse flush failed", exc_info=True)


def get_langfuse_client():
    """Return the existing initialized Langfuse client (or None if disabled)."""
    return _langfuse_client


def send_eval_scores_to_langfuse(
    experiment_id: str,
    test_id: str,
    category: str,
    scores: dict[str, float | None],
    metadata: dict | None = None,
) -> str | None:
    """Record evaluation scores in the existing Langfuse project without breaking existing tracing.

    Returns the Langfuse trace ID if created, otherwise None.
    """
    if not _langfuse_enabled or _langfuse_client is None:
        return None
    try:
        with _langfuse_client.start_as_current_observation(
            name=f"eval:{experiment_id}:{test_id}",
            as_type="span",
            metadata={"experiment_id": experiment_id, "test_id": test_id, "category": category, **(metadata or {})},
        ):
            trace_id = _langfuse_client.get_current_trace_id()
            for name, value in scores.items():
                if value is None:
                    continue
                _langfuse_client.create_score(
                    trace_id=trace_id,
                    name=name,
                    value=float(value),
                    comment=f"experiment={experiment_id} test_id={test_id} category={category}",
                )
            return trace_id
    except Exception:
        log.warning("Failed sending eval score to Langfuse for %s", test_id, exc_info=True)
        return None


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
        "langfuse_enabled": _langfuse_enabled,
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
