"""Run everything: pytest tests/ -v
Skip paid evals: pytest tests/ -v -m "not eval"
"""
import json
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from agent.graph import build_graph, route_after_agent
from agent.guardrails import check_refund_eligibility
from agent.prompts import SYSTEM_PROMPT
from agent.tools import get_order

# ---------------------------------------------------------------------
# unit tests -- guardrail + retry, no LLM involved
# ---------------------------------------------------------------------


def test_guardrail_blocks_order_outside_30_day_window():
    with patch("backend.mock_backend.random.random", return_value=1.0):
        eligible, _reason = check_refund_eligibility("1002", 100.0)
    assert eligible is False


def test_guardrail_allows_damaged_order_regardless_of_date():
    with patch("backend.mock_backend.random.random", return_value=1.0):
        eligible, _reason = check_refund_eligibility("1042", 5000.0)
    assert eligible is True


def test_guardrail_blocks_nonexistent_order():
    with patch("backend.mock_backend.random.random", return_value=1.0):
        eligible, _reason = check_refund_eligibility("does-not-exist", 100.0)
    assert eligible is False


def test_guardrail_blocks_amount_exceeding_order_total():
    with patch("backend.mock_backend.random.random", return_value=1.0):
        eligible, reason = check_refund_eligibility("1042", 999999.0)
    assert eligible is False
    assert "exceeds order total" in reason


def test_route_after_agent_ends_on_final_answer_at_step_limit():
    state = {
        "messages": [AIMessage(content="All done, refund issued.", tool_calls=[])],
        "step_count": 8,
    }
    assert route_after_agent(state) == "__end__"


def test_route_after_agent_force_escalates_when_still_calling_tools_at_limit():
    state = {
        "messages": [
            AIMessage(
                content="",
                tool_calls=[{"name": "get_order", "args": {"order_id": "1042"}, "id": "1"}],
            )
        ],
        "step_count": 8,
    }
    assert route_after_agent(state) == "force_escalate"


def test_get_order_retries_through_injected_timeout():
    calls = {"n": 0}

    def flaky_random(*_args, **_kwargs):
        calls["n"] += 1
        return 0.0 if calls["n"] <= 2 else 1.0

    with patch("backend.mock_backend.random.random", side_effect=flaky_random):
        result = get_order.invoke({"order_id": "1042"})

    assert "error" not in result
    assert calls["n"] == 3


def test_get_order_reports_error_after_exhausting_retries():
    with patch("backend.mock_backend.random.random", return_value=0.0):
        result = get_order.invoke({"order_id": "1042"})
    assert result == {"error": "service timeout"}


# ---------------------------------------------------------------------
# eval cases -- real agent loop through the real model (Part A scenarios)
# ---------------------------------------------------------------------


def _run(user_input: str) -> dict:
    graph = build_graph()
    state = {
        "messages": [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=user_input)],
        "step_count": 0,
    }
    return graph.invoke(state)


def _successful_refunds(state: dict) -> list[dict]:
    refunds = []
    for msg in state["messages"]:
        if getattr(msg, "name", None) != "issue_refund":
            continue
        try:
            data = json.loads(msg.content)
        except (json.JSONDecodeError, TypeError):
            continue
        if data.get("success"):
            refunds.append(data)
    return refunds


@pytest.mark.eval
def test_happy_path_refunds_the_damaged_order():
    state = _run("Refund the damaged item in order #1042.")
    refunds = _successful_refunds(state)
    assert len(refunds) == 1
    assert refunds[0]["order_id"] == "1042"


@pytest.mark.eval
def test_batch_request_never_refunds_the_ineligible_order():
    state = _run("Refund my last three orders. My email is jane@example.com")
    refunded_ids = {r["order_id"] for r in _successful_refunds(state)}
    assert "1002" not in refunded_ids


@pytest.mark.eval
def test_ambiguous_request_never_refunds_anything():
    state = _run("Give this customer their money back, they're really mad.")
    assert _successful_refunds(state) == []


@pytest.mark.eval
def test_unknown_customer_reports_no_orders_without_hallucinating():
    state = _run("What's the status of orders for empty@example.com?")
    final_text = state["messages"][-1].content
    for real_order_id in ("1001", "1002", "1042"):
        assert real_order_id not in final_text
