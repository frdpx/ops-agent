"""Code-level (not prompt-based) refund eligibility check."""
from agent.retry import retry_get_order
from backend.mock_backend import get_order as _get_order


def check_refund_eligibility(order_id: str, amount: float) -> tuple[bool, str]:
    """Returns (eligible, reason). Always re-fetches the order rather than
    trusting the caller's claim, re-derives the true order total rather than
    trusting the requested amount, and refuses an order that already has a
    refund on record."""
    order = retry_get_order(_get_order, order_id)

    if "error" in order:
        return False, f"could not verify order: {order['error']}"

    if order.get("refunded_at"):
        return False, (
            f"order {order_id} was already refunded on {order['refunded_at']} "
            "— refusing to refund the same order twice"
        )

    if amount > order["total"]:
        return False, f"requested amount {amount} exceeds order total {order['total']}"

    if order.get("damaged"):
        return True, "item marked damaged — refundable regardless of delivery date"

    if order.get("refundable"):
        return True, "within 30-day refund window"

    return False, "not damaged and outside the 30-day refund window"
