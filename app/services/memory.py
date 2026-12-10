"""Persistent multi-turn conversation memory backed by SQLite."""
from datetime import datetime, timezone
from app.core.config import get_settings
from app.services.audit import get_connection

settings = get_settings()


def get_history(conversation_id: str, max_turns: int | None = None) -> list[dict]:
    if not conversation_id:
        return []
    limit = (max_turns or settings.memory_turns) * 2
    con = get_connection()
    rows = con.execute(
        """SELECT role, content, created_at FROM (
            SELECT id, role, content, created_at
            FROM chat_messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT ?
        ) recent ORDER BY id ASC""",
        (conversation_id, limit),
    ).fetchall()
    con.close()
    return [dict(r) for r in rows]


def save_turn(conversation_id: str, question: str, answer: str) -> None:
    if not conversation_id:
        return
    now = datetime.now(timezone.utc).isoformat()
    con = get_connection()
    con.executemany(
        "INSERT INTO chat_messages(conversation_id, role, content, created_at) VALUES (?, ?, ?, ?)",
        [
            (conversation_id, "user", question, now),
            (conversation_id, "assistant", answer, now),
        ],
    )
    con.commit()
    con.close()


def list_messages(conversation_id: str, limit: int = 100) -> list[dict]:
    con = get_connection()
    rows = con.execute(
        """SELECT role, content, created_at
        FROM chat_messages
        WHERE conversation_id = ?
        ORDER BY id ASC
        LIMIT ?""",
        (conversation_id, limit),
    ).fetchall()
    con.close()
    return [dict(r) for r in rows]
