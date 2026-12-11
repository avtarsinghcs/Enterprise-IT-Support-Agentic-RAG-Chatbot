"""Agent workflow and MCP DateTime server/client tests."""
import pytest
from app.services.mcp_client import call_datetime_mcp_tool
from app.rag import workflow


@pytest.mark.agent
def test_mcp_datetime_server_tools():
    res_ist = call_datetime_mcp_tool("get_current_datetime", {"timezone_name": "IST"})
    assert res_ist["timezone"] == "Asia/Kolkata"
    assert "date" in res_ist and "time_24h" in res_ist

    res_conv = call_datetime_mcp_tool("convert_timezone", {"time_str": "12:00", "from_tz": "UTC", "to_tz": "IST"})
    assert res_conv["to_timezone"] == "Asia/Kolkata"

    res_days = call_datetime_mcp_tool("days_between_dates", {"start_date": "2026-12-01", "end_date": "2026-12-11"})
    assert res_days["days_difference"] == 10


@pytest.mark.agent
def test_mcp_datetime_handles_invalid_inputs_gracefully():
    bad_time = call_datetime_mcp_tool("convert_timezone", {"time_str": "not-a-time", "from_tz": "UTC", "to_tz": "IST"})
    assert "error" in bad_time

    bad_date = call_datetime_mcp_tool("days_between_dates", {"start_date": "bad", "end_date": "2026-12-11"})
    assert "error" in bad_date


@pytest.mark.agent
def test_after_kb_routes_internal_policy_to_insufficient():
    state = {"kb_grade": "weak", "strict_user_kb": False, "question": "How many paid leaves are allowed in our company?"}
    assert workflow.after_kb(state) == "insufficient"

    state_ext = {"kb_grade": "weak", "strict_user_kb": False, "question": "Latest Kubernetes release notes?"}
    assert workflow.after_kb(state_ext) == "search_web"

    state_user_internal = {"kb_grade": "weak", "strict_user_kb": True, "question": "What does the uploaded document say about WFH policy?"}
    assert workflow.after_kb(state_user_internal) == "insufficient"

    state_user_web = {"kb_grade": "weak", "strict_user_kb": True, "question": "What is the latest Microsoft Teams outage guidance?"}
    assert workflow.after_kb(state_user_web) == "search_web"


@pytest.mark.agent
def test_validate_output_node_blocks_leaked_secret():
    state = {"answer": "Your secret key is gsk_1234567890abcdefghijklmnop", "trace": []}
    out = workflow.validate_output(state)
    assert out["output_blocked"] is True
    assert out["source_used"] == "guardrail_blocked"
