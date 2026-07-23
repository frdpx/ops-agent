"""Shared retry helper for the flaky get_order backend call."""
import time

MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 0.3


def retry_get_order(get_order_fn, order_id: str) -> dict:
    result = None
    for attempt in range(MAX_ATTEMPTS):
        result = get_order_fn(order_id)
        if "error" not in result:
            return result
        if attempt < MAX_ATTEMPTS - 1:
            time.sleep(RETRY_DELAY_SECONDS)
    return result
