import time
from typing import Annotated, Literal, TypedDict

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from agent.config import MAX_STEPS, MODEL_NAME
from agent.observability import (
    log_agent_turn,
    log_clarification,
    log_force_escalate,
    tool_call_logger,
)
from agent.tools import ALL_TOOLS, escalate_to_human

DEFAULT_CLARIFICATION = "Could you clarify what you'd like me to do?"

MODEL_CALL_MAX_ATTEMPTS = 3
MODEL_CALL_RETRY_DELAY_SECONDS = 1.0


class AgentState(TypedDict):
    messages: Annotated[list, add_messages]
    step_count: int


_model = ChatAnthropic(model=MODEL_NAME)
_model_with_tools = _model.bind_tools(ALL_TOOLS)


def agent_node(state: AgentState) -> dict:
    response = None
    for attempt in range(MODEL_CALL_MAX_ATTEMPTS):
        try:
            response = _model_with_tools.invoke(state["messages"])
            break
        except Exception:
            if attempt == MODEL_CALL_MAX_ATTEMPTS - 1:
                raise
            time.sleep(MODEL_CALL_RETRY_DELAY_SECONDS)
    new_step_count = state.get("step_count", 0) + 1
    log_agent_turn(new_step_count, response)
    return {"messages": [response], "step_count": new_step_count}


def _last_seen_order_id(state: AgentState) -> str:
    for msg in reversed(state["messages"]):
        for call in getattr(msg, "tool_calls", None) or []:
            order_id = call.get("args", {}).get("order_id")
            if order_id:
                return order_id
    return "unknown"


def force_escalate_node(state: AgentState) -> dict:
    order_id = _last_seen_order_id(state)
    note = (
        f"Agent exceeded the {MAX_STEPS}-step reasoning limit without "
        "resolving the request. Escalating for human review."
    )
    try:
        result = escalate_to_human.invoke({"order_id": order_id, "note": note})
        ticket_number = result.get("ticket_number")
        log_force_escalate(order_id, ticket_number)
        content = (
            "I wasn't able to resolve this within the allowed number of steps, "
            f"so I've escalated it to a human agent (ticket {ticket_number})."
        )
    except Exception as exc:
        log_force_escalate(order_id, None, error=str(exc))
        content = (
            "I wasn't able to resolve this within the allowed number of steps, "
            f"and automatic escalation also failed for order {order_id}. "
            "Please escalate this to a human agent manually."
        )
    return {"messages": [AIMessage(content=content)]}


def _pending_clarification(state: AgentState) -> str | None:
    """The question the model just asked, if its latest turn called
    ask_clarification. Read off the tool call's args rather than the
    ToolMessage so there is no JSON string to parse."""
    last_ai = next(
        (msg for msg in reversed(state["messages"]) if isinstance(msg, AIMessage)), None
    )
    for call in getattr(last_ai, "tool_calls", None) or []:
        if call["name"] == "ask_clarification":
            return call.get("args", {}).get("question") or DEFAULT_CLARIFICATION
    return None


def clarify_node(state: AgentState) -> dict:
    question = _pending_clarification(state) or DEFAULT_CLARIFICATION
    log_clarification(question)
    return {"messages": [AIMessage(content=question)]}


def route_after_agent(state: AgentState) -> Literal["tools", "force_escalate", "__end__"]:
    last_message = state["messages"][-1]
    if not getattr(last_message, "tool_calls", None):
        return END
    # A model that keeps requesting tools gets cut off at MAX_STEPS, but a
    # final answer with no further tool calls is never overridden.
    if state.get("step_count", 0) >= MAX_STEPS:
        return "force_escalate"
    return "tools"


def route_after_tools(state: AgentState) -> Literal["agent", "clarify"]:
    # ask_clarification is a dead end by construction: the run stops and the
    # question goes to the rep, rather than looping back for another model
    # turn that might decide to act on the ambiguity anyway.
    return "clarify" if _pending_clarification(state) else "agent"


def build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", ToolNode(ALL_TOOLS, wrap_tool_call=tool_call_logger))
    graph.add_node("force_escalate", force_escalate_node)
    graph.add_node("clarify", clarify_node)

    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route_after_agent)
    graph.add_conditional_edges("tools", route_after_tools)
    graph.add_edge("force_escalate", END)
    graph.add_edge("clarify", END)

    return graph.compile()
