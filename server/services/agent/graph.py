
import logging

from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from .state import AgentState, RuntimeContext
from .nodes import (
    check_index,
    call_model,
    route_after_model,
    increment_tool_steps,
    finalize,
    synthesize,
)
from .tools import REPOSITORY_TOOLS


logger = logging.getLogger(__name__)


def build_graph(checkpointer=None):
    """
    Build and compile the Unravel LangGraph agent.

    The checkpointer is optional for now.
    We will integrate PostgreSQL persistence later.
    """

    # 1. Create the graph builder.
    builder = StateGraph(
        state_schema=AgentState,
        context_schema=RuntimeContext,
    )

    # 2. Create the ToolNode.
    tool_node = ToolNode(
        tools=REPOSITORY_TOOLS,
    )

    # 3. Register graph nodes.
    builder.add_node("check_index", check_index)

    builder.add_node("call_model", call_model)

    builder.add_node("tools", tool_node)

    builder.add_node(
        "increment_tool_steps",
        increment_tool_steps,
    )

    builder.add_node("finalize", finalize)

    builder.add_node("synthesize", synthesize)

    # 4. Define the starting point.
    builder.add_edge(
        START,
        "check_index",
    )

    # 5. Index check -> LLM.
    builder.add_edge(
        "check_index",
        "call_model",
    )

    # 6. Conditional routing after the LLM.
    builder.add_conditional_edges(
        "call_model",
        route_after_model,
        {
            "tools": "tools",
            "finalize": "finalize",
            "synthesize": "synthesize",
        },
    )

    # 7. Execute tools -> increment budget.
    builder.add_edge(
        "tools",
        "increment_tool_steps",
    )

    # 8. Return to the LLM after tool execution.
    builder.add_edge(
        "increment_tool_steps",
        "call_model",
    )

    # 9. Both final paths terminate the graph.
    builder.add_edge(
        "finalize",
        END,
    )

    builder.add_edge(
        "synthesize",
        END,
    )

    # 10. Compile the graph into an executable application.
    graph = builder.compile(
        checkpointer=checkpointer,
    )

    logger.info("Unravel LangGraph agent compiled successfully")

    return graph
