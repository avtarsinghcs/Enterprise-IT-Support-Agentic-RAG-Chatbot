"""FastAPI endpoint tests covering health probes, chat, HITL, approvals auth, tickets, and DB overview."""
import pytest


@pytest.mark.api
def test_health_and_home_endpoints(api_client):
    assert api_client.get("/").status_code == 200
    assert api_client.get("/api/health").json()["status"] == "ok"
    assert api_client.get("/health/live").json()["status"] == "alive"
    assert api_client.get("/health/ready").json()["status"] == "ready"


@pytest.mark.api
def test_approvals_authorization_enforced(api_client):
    r_user = api_client.get("/api/approvals", headers={"X-User-Role": "user"})
    assert r_user.status_code == 403
    r_admin = api_client.get("/api/approvals", headers={"X-User-Role": "admin"})
    assert r_admin.status_code == 200


@pytest.mark.api
def test_tickets_api_end_to_end(api_client):
    r_new = api_client.post("/api/tickets", json={"user_name": "Avtar", "question": "What is our dental plan?"})
    assert r_new.status_code == 200
    tid = r_new.json()["ticket"]["id"]

    # User cannot resolve their own ticket
    r_forbid = api_client.post(f"/api/tickets/{tid}/resolve", headers={"X-User-Role": "user"}, json={"answer": "Free"})
    assert r_forbid.status_code == 403

    # Admin resolves ticket
    r_ok = api_client.post(f"/api/tickets/{tid}/resolve", headers={"X-User-Role": "admin"}, json={"answer": "Covered under Group Health."})
    assert r_ok.status_code == 200
    assert r_ok.json()["ticket"]["status"] == "resolved"


@pytest.mark.api
def test_chat_input_validation_and_hitl(api_client):
    # Too short question rejected by Pydantic
    assert api_client.post("/api/chat", json={"question": "a"}).status_code == 422

    # HITL triggered in User mode
    r_hitl = api_client.post("/api/chat", json={"question": "Please delete old VPN accounts", "user_role": "user", "user_name": "Avtar"})
    assert r_hitl.status_code == 200
    assert r_hitl.json()["source_used"] == "pending_approval"


@pytest.mark.api
def test_feedback_and_observability_endpoints(api_client):
    assert api_client.post("/api/feedback", json={"rating": 1, "note": "helpful"}).json()["saved"] is True
    obs = api_client.get("/api/admin/observability").json()
    assert "total_queries" in obs and "guardrails" in obs and "node_latencies" in obs
