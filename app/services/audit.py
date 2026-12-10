import json
from pathlib import Path
import sqlite3
from datetime import datetime, timezone
from app.core.config import get_settings

settings = get_settings()


def get_connection() -> sqlite3.Connection:
    Path(settings.audit_db_path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(settings.audit_db_path)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    con = get_connection()
    cur = con.cursor()
    cur.execute(
        """CREATE TABLE IF NOT EXISTS query_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            question TEXT NOT NULL,
            source_used TEXT NOT NULL,
            trace_json TEXT NOT NULL,
            latency_ms REAL DEFAULT 0
        )"""
    )
    # Add latency_ms column if migrating an existing DB
    cols = {row["name"] for row in cur.execute("PRAGMA table_info(query_audit)").fetchall()}
    if "latency_ms" not in cols:
        cur.execute("ALTER TABLE query_audit ADD COLUMN latency_ms REAL DEFAULT 0")

    cur.execute(
        """CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_conv ON chat_messages(conversation_id, id)"
    )

    cur.execute(
        """CREATE TABLE IF NOT EXISTS approvals (
            id TEXT PRIMARY KEY,
            requester TEXT NOT NULL,
            question TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            reviewer TEXT,
            decision_note TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            reviewed_at TEXT
        )"""
    )

    cur.execute(
        """CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            details_json TEXT NOT NULL
        )"""
    )

    cur.execute(
        """CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            conversation_id TEXT DEFAULT '',
            rating INTEGER NOT NULL,
            note TEXT DEFAULT ''
        )"""
    )

    cur.execute(
        """CREATE TABLE IF NOT EXISTS trace_spans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            request_id TEXT NOT NULL,
            span_name TEXT NOT NULL,
            duration_ms REAL NOT NULL,
            status TEXT NOT NULL
        )"""
    )

    con.commit()
    con.close()


def write_audit(
    question: str,
    source_used: str,
    trace: list[str],
    latency_ms: float = 0.0,
) -> None:
    con = get_connection()
    con.execute(
        "INSERT INTO query_audit(created_at, question, source_used, trace_json, latency_ms) VALUES (?, ?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), question, source_used, json.dumps(trace), round(latency_ms, 2)),
    )
    con.commit()
    con.close()


def log_event(actor: str, action: str, details: dict | None = None) -> None:
    con = get_connection()
    con.execute(
        "INSERT INTO audit_events(created_at, actor, action, details_json) VALUES (?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), actor, action, json.dumps(details or {})),
    )
    con.commit()
    con.close()



def log_event(actor: str, action: str, details: dict | None = None) -> None:
    con = get_connection()
    con.execute(
        "INSERT INTO audit_events(created_at, actor, action, details_json) VALUES (?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), actor, action, json.dumps(details or {})),
    )
    con.commit()
    con.close()