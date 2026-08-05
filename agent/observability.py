"""JSON-lines trace logging for the agent loop (logs/trace.jsonl)."""
import json
import time
from pathlib import Path

LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "trace.jsonl"


def _write(event: dict) -> None:
    LOG_PATH.parent.mkdir(exist_ok=True)
    event["ts"] = time.time()
    with open(LOG_PATH, "a") as f:
        f.write(json.dumps(event, default=str) + "\n")


def log_agent_turn(step_count: int, ai_message) -> None:
    tool_calls = getattr(ai_message, "tool_calls", None) or []
    _write({
        "type": "agent_turn",
        "step": step_count,
        "requested_tools": [tc["name"] for tc in tool_calls],
        "final_text": ai_message.content if not tool_calls else None,
    })


def log_clarification(question: str) -> None:
    _write({"type": "clarification", "question": question})


def log_force_escalate(order_id: str, ticket_number: str | None, error: str | None = None) -> None:
    _write({
        "type": "force_escalate",
        "order_id": order_id,
        "ticket_number": ticket_number,
        "error": error,
    })


def tool_call_logger(request, handler):
    start = time.perf_counter()
    name = request.tool_call["name"]
    args = request.tool_call["args"]
    result = None
    status = "success"
    try:
        result = handler(request)
        status = getattr(result, "status", "success")
        return result
    except Exception as exc:
        status = "error"
        result = exc
        raise
    finally:
        _write({
            "type": "tool_call",
            "tool": name,
            "args": args,
            "status": status,
            "result": getattr(result, "content", str(result)),
            "duration_ms": round((time.perf_counter() - start) * 1000, 1),
        })
