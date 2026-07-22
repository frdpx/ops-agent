"""Code-level (not prompt-based) refund eligibility check."""
import time

from backend.mock_backend import get_order as _get_order

_MAX_ATTEMPTS = 3
_RETRY_DELAY_SECONDS = 0.3


def check_refund_eligibility(order_id: str) -> tuple[bool, str]:
    """Returns (eligible, reason). Always re-fetches the order rather than
    trusting the caller's claim."""
    order = None
    for attempt in range(_MAX_ATTEMPTS):
        order = _get_order(order_id)
        if "error" not in order:
            break
        if attempt < _MAX_ATTEMPTS - 1:
            time.sleep(_RETRY_DELAY_SECONDS)

    if "error" in order:
        return False, f"could not verify order: {order['error']}"

    if order.get("damaged"):
        return True, "item marked damaged — refundable regardless of delivery date"

    if order.get("refundable"):
        return True, "within 30-day refund window"

    return False, "not damaged and outside the 30-day refund window"
