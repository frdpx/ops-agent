import time
from typing import Annotated, Literal, TypedDict

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from agent.config import MAX_STEPS, MODEL_NAME
from agent.observability import log_agent_turn, log_force_escalate, tool_call_logger
from agent.tools import ALL_TOOLS, escalate_to_human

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


def route_after_agent(state: AgentState) -> Literal["tools", "force_escalate", "__end__"]:
    last_message = state["messages"][-1]
    if not getattr(last_message, "tool_calls", None):
        return END
    # A model that keeps requesting tools gets cut off at MAX_STEPS, but a
    # final answer with no further tool calls is never overridden.
    if state.get("step_count", 0) >= MAX_STEPS:
        return "force_escalate"
    return "tools"


def build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", ToolNode(ALL_TOOLS, wrap_tool_call=tool_call_logger))
    graph.add_node("force_escalate", force_escalate_node)

    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route_after_agent)
    graph.add_edge("tools", "agent")
    graph.add_edge("force_escalate", END)

    return graph.compile()
