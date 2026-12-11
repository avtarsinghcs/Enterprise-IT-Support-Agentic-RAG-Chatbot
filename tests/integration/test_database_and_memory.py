"""Integration tests for isolated enterprise DB, memory, HITL approvals, and support tickets."""
import pytest
from app.services.database import (
    get_database_overview,
    create_support_ticket,
    list_support_tickets,
    resolve_support_ticket,
)
from app.services.memory import save_turn, get_history, list_messages
from app.services.hitl import create_approval_request, list_approvals, decide_approval


@pytest.mark.integration
def test_database_seeded_with_employees_and_tickets(isolated_env):
    ov = get_database_overview()
    assert len(ov["employees"]) == 8
    assert len(ov["it_tickets"]) == 6
    assert any("Avtar" in e["name"] for e in ov["employees"])


@pytest.mark.integration
def test_persistent_conversation_memory_roundtrip(isolated_env):
    cid = "conv-test-001"
    save_turn(cid, "How do I connect to VPN?", "Use SinghSecure VPN Client.")
    save_turn(cid, "What about MFA?", "Use Company Authenticator App.")
    hist = get_history(cid)
    assert len(hist) == 4
    assert hist[0]["role"] == "user"
    assert len(list_messages(cid)) == 4


@pytest.mark.integration
def test_hitl_approval_lifecycle(isolated_env):
    req = create_approval_request("Delete old VPN accounts", "Data deletion request", requester="Avtar")
    assert req["status"] == "pending"
    all_reqs = list_approvals()
    assert any(r["id"] == req["id"] for r in all_reqs)
    decided = decide_approval(req["id"], approve=True, reviewer="admin", note="Approved for cleanup")
    assert decided is not None and decided["status"] == "approved"


@pytest.mark.integration
def test_support_ticket_user_admin_resolution(isolated_env):
    t = create_support_ticket("Avtar", "How many paid leaves are allowed?")
    assert t["status"] == "unresolved"
    user_tickets = list_support_tickets(user_role="user", user_name="Avtar")
    assert len(user_tickets) == 1
    other_tickets = list_support_tickets(user_role="user", user_name="Priya")
    assert len(other_tickets) == 0

    resolved = resolve_support_ticket(t["id"], "20 paid leaves per year.", resolved_by="admin")
    assert resolved["status"] == "resolved"
    assert "20 paid leaves" in resolved["admin_answer"]
