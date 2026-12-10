"""Human-in-the-Loop (HITL) approval workflow for sensitive IT actions."""
from datetime import datetime, timezone
import re
import uuid
from app.services.audit import get_connection, log_event

HITL_TRIGGERS: list[tuple[str, re.Pattern[str]]] = [
    ("Data deletion request", re.compile(r"\bdelete\b", re.I)),
    ("Bulk data export request", re.compile(r"\bexport\b", re.I)),
    ("External data transfer request", re.compile(r"\bsend\s+to\b", re.I)),
    ("Policy modification request", re.compile(r"\bupdate\s+policy\b", re.I)),
    ("Access revocation request", re.compile(r"\brevoke\s+(?:access|permissions?|credentials?)\b", re.I)),
    ("Account disablement request", re.compile(r"\bdisable\s+(?:user|account)\b", re.I)),
    ("Privilege escalation request", re.compile(r"\bgrant\s+(?:admin|root|superuser)\b", re.I)),
]


def detect_hitl_trigger(question: str) -> str | None:
    for reason, pattern in HITL_TRIGGERS:
        if pattern.search(question or ""):
            return reason
    return None


def create_approval_request(question: str, reason: str, requester: str = "user") -> dict:
    approval_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    con = get_connection()
    con.execute(
        """INSERT INTO approvals(id, requester, question, reason, status, created_at)
        VALUES (?, ?, ?, ?, 'pending', ?)""",
        (approval_id, requester, question, reason, now),
    )
    con.commit()
    con.close()
    log_event(requester, "approval_requested", {"approval_id": approval_id, "reason": reason})
    return {
        "id": approval_id,
        "requester": requester,
        "question": question,
        "reason": reason,
        "status": "pending",
        "created_at": now,
    }


def list_approvals(limit: int = 100) -> list[dict]:
    con = get_connection()
    rows = con.execute(
        """SELECT id, requester, question, reason, status, reviewer, decision_note, created_at, reviewed_at
        FROM approvals
        ORDER BY created_at DESC
        LIMIT ?""",
        (limit,),
    ).fetchall()
    con.close()
    return [dict(r) for r in rows]


def decide_approval(approval_id: str, approve: bool, reviewer: str, note: str = "") -> dict | None:
    new_status = "approved" if approve else "rejected"
    now = datetime.now(timezone.utc).isoformat()
    con = get_connection()
    cur = con.execute(
        """UPDATE approvals
        SET status = ?, reviewer = ?, decision_note = ?, reviewed_at = ?
        WHERE id = ? AND status = 'pending'""",
        (new_status, reviewer, note, now, approval_id),
    )
    con.commit()
    updated = cur.rowcount
    row = con.execute(
        "SELECT id, requester, question, reason, status, reviewer, decision_note, created_at, reviewed_at FROM approvals WHERE id = ?",
        (approval_id,),
    ).fetchone()
    con.close()
    if updated == 0:
        return None
    log_event(reviewer, "approval_decided", {"approval_id": approval_id, "approved": approve, "note": note})
    return dict(row) if row else None
