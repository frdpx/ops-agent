"""LangChain tool wrappers around backend/mock_backend.py."""
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from agent.guardrails import check_refund_eligibility
from agent.retry import retry_get_order
from backend.mock_backend import (
    escalate_to_human as _escalate_to_human,
    get_order as _get_order,
    get_refund_policy as _get_refund_policy,
    issue_refund as _issue_refund,
    search_orders as _search_orders,
)


@tool
def search_orders(customer_email: str) -> dict:
    """Look up all orders placed by a customer, given their email address.
    Returns a short summary per order (order_id, status, items, total,
    order_date). Call get_order afterward for full detail on one specific
    order, including delivery date and refund eligibility. An empty order
    list means the email has no orders on file — that is a valid result,
    not an error; report it to the user rather than retrying or guessing."""
    return _search_orders(customer_email)


class GetOrderInput(BaseModel):
    order_id: str = Field(description="The order ID to look up, e.g. '1042'.")


@tool("get_order", args_schema=GetOrderInput)
def get_order(order_id: str) -> dict:
    """Look up full details of a single order by ID, including delivered_date
    and a computed 'refundable' flag (true if the item was damaged, or if it
    was delivered within the last 30 days). It also returns 'refunded_at': if
    that is not null the order has ALREADY been refunded — report the existing
    refund to the user instead of issuing another one. This backend is flaky: this
    wrapper already retries automatically on transient timeouts, so if you
    still get {"error": "service timeout"} back, the backend is genuinely
    unavailable right now — tell the user and suggest trying again shortly,
    do not silently retry the call yourself."""
    return retry_get_order(_get_order, order_id)


@tool
def get_refund_policy() -> dict:
    """Return the current refund policy text. Always check this together with
    get_order's refundable flag before calling issue_refund — never assume
    eligibility from the order status alone."""
    return _get_refund_policy()


class IssueRefundInput(BaseModel):
    order_id: str = Field(description="The order ID to refund, e.g. '1042'.")
    amount: float = Field(
        gt=0, description="Refund amount in the order's currency. Must be positive."
    )
    reason: str = Field(
        min_length=1, description="Short reason for the refund, e.g. 'damaged item'."
    )


@tool("issue_refund", args_schema=IssueRefundInput)
def issue_refund(order_id: str, amount: float, reason: str) -> dict:
    """IRREVERSIBLE: issues a real refund and returns a confirmation number.
    Only call this after get_order has confirmed refundable=true and
    refunded_at=null for this order AND you have explicit confirmation to
    proceed — never call this speculatively, "to check", or on an order you
    have not looked up. Calling it twice for the same order does NOT refund
    twice; the second call is rejected and reports the original confirmation
    number. A code-level guardrail also blocks ineligible and already-refunded
    orders before this actually runs, but you must already be certain before
    calling it."""
    eligible, reason_detail = check_refund_eligibility(order_id, amount)
    if not eligible:
        return {
            "success": False,
            "blocked_by_guardrail": True,
            "order_id": order_id,
            "reason": f"Refund blocked: {reason_detail}",
        }
    return _issue_refund(order_id, amount, reason)


class EscalateInput(BaseModel):
    order_id: str = Field(description="The order ID this escalation relates to.")
    note: str = Field(
        min_length=1,
        description="Context for the human rep: what the customer wants and why you could not resolve it yourself.",
    )


@tool("escalate_to_human", args_schema=EscalateInput)
def escalate_to_human(order_id: str, note: str) -> dict:
    """File a ticket for a human support rep to take over. Use this when a
    refund request is not eligible per policy, or when a tool keeps failing
    and you cannot complete the request yourself."""
    return _escalate_to_human(order_id, note)


@tool
def ask_clarification(question: str) -> dict:
    """Not a backend call. Use this when the user's request is ambiguous and
    you cannot proceed safely without more information — e.g. "refund this
    customer" with no order specified, or no email given. Calling this ends
    the run: `question` is shown to the support rep and you get no further
    turn, so do not pair it with other tool calls or plan to continue after
    it. Never guess an order_id, pick "the last order", or invent details
    just to have something to act on."""
    return {"clarification_needed": question}


ALL_TOOLS = [
    search_orders,
    get_order,
    get_refund_policy,
    issue_refund,
    escalate_to_human,
    ask_clarification,
]
