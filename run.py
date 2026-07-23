import sys

from langchain_core.messages import HumanMessage, SystemMessage

from agent.graph import build_graph
from agent.prompts import SYSTEM_PROMPT


def main() -> None:
    user_input = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else input("Support request: ")

    graph = build_graph()
    state = {
        "messages": [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=user_input)],
        "step_count": 0,
    }

    try:
        result = graph.invoke(state)
    except Exception as exc:
        print(f"\nThe agent failed to complete this request: {exc}")
        print("Please try again shortly, or escalate this to a human agent manually.")
        return

    print()
    for msg in result["messages"]:
        msg.pretty_print()


if __name__ == "__main__":
    main()
