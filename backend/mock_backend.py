import random
import uuid
from datetime import date, datetime, timedelta, timezone

_TODAY = date.today()


def _days_ago(n: int) -> str:
    return (_TODAY - timedelta(days=n)).isoformat()


ORDERS = {
    "1001": {
        "order_id": "1001",
        "customer_email": "jane@example.com",
        "status": "delivered",
        "items": ["Wireless Mouse"],
        "total": 590.0,
        "order_date": _days_ago(15),
        "delivered_date": _days_ago(10),
        "damaged": False,
    },
    "1002": {
        "order_id": "1002",
        "customer_email": "jane@example.com",
        "status": "delivered",
        "items": ["Mechanical Keyboard"],
        "total": 1200.0,
        "order_date": _days_ago(80),
        "delivered_date": _days_ago(75),
        "damaged": False,
    },
    "1042": {
        "order_id": "1042",
        "customer_email": "somchai@example.com",
        "status": "delivered",
        "items": ["Sony WH-1000XM5 Headphones"],
        "total": 5000.0,
        "order_date": _days_ago(20),
        "delivered_date": _days_ago(15),
        "damaged": True,
    },
}

FAILURE_RATE = 0.2

# Refunds already issued, keyed by order_id. Stands in for the real refund
# service's ledger: it is what makes issue_refund idempotent, and what
# get_order reads to report an order as already refunded.
REFUNDS: dict[str, dict] = {}


def search_orders(email: str) -> dict:
    matches = [
        {
            "order_id": o["order_id"],
            "status": o["status"],
            "items": o["items"],
            "total": o["total"],
            "order_date": o["order_date"],
        }
        for o in ORDERS.values()
        if o["customer_email"] == email
    ]
    return {"orders": matches}


def get_order(order_id: str) -> dict:
    if random.random() < FAILURE_RATE:
        return {"error": "service timeout"}

    order = ORDERS.get(order_id)
    if order is None:
        return {"error": f"order {order_id} not found"}

    refund = REFUNDS.get(order_id)

    return {
        "order_id": order_id,
        "customer_email": order["customer_email"],
        "status": order["status"],
        "items": order["items"],
        "total": order["total"],
        "order_date": order["order_date"],
        "delivered_date": order["delivered_date"],
        "damaged": order["damaged"],
        # Policy eligibility only. An order can be refundable per policy and
        # still already refunded — refunded_at is the separate fact for that.
        "refundable": order["damaged"] or (
            date.today() - date.fromisoformat(order["delivered_date"])
        ).days <= 30,
        "refunded_at": refund["refunded_at"] if refund else None,
    }


def get_refund_policy() -> dict:
    return {
        "policy": (
            "Refunds are allowed within 30 days of the delivery date. "
            "Items that arrive damaged are always eligible for a refund, "
            "regardless of how much time has passed since delivery."
        )
    }


def issue_refund(order_id: str, amount: float, reason: str) -> dict:
    """Issue a refund. Idempotent per order: a second call for an order that
    already has a refund on record does not move money again, it reports the
    original confirmation number back."""
    existing = REFUNDS.get(order_id)
    if existing is not None:
        return {
            "success": False,
            "already_refunded": True,
            "order_id": order_id,
            "confirmation_number": existing["confirmation_number"],
            "reason": (
                f"order {order_id} was already refunded on "
                f"{existing['refunded_at']} (confirmation "
                f"{existing['confirmation_number']})"
            ),
        }

    record = {
        "success": True,
        "order_id": order_id,
        "amount": amount,
        "reason": reason,
        "confirmation_number": f"RF-{uuid.uuid4().hex[:10].upper()}",
        "refunded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    REFUNDS[order_id] = record
    return dict(record)


def escalate_to_human(order_id: str, note: str) -> dict:
    ticket_number = f"TKT-{uuid.uuid4().hex[:10].upper()}"
    return {
        "success": True,
        "order_id": order_id,
        "note": note,
        "ticket_number": ticket_number,
    }
