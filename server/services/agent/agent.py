
import logging
from typing import AsyncGenerator
from uuid import UUID

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from sqlalchemy.ext.asyncio import AsyncSession
from services.agent.graph import build_graph
from services.agent.state import RuntimeContext
from db.database import AsyncSessionLocal
from prompts.agent_prompts import AGENT_SYSTEM_PROMPT

logger = logging.getLogger(__name__)


async def run_agent(
    message: str,
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    conversation_id: UUID,
    user_message_id: UUID,
    model: str | None = None,
) -> AsyncGenerator[dict, None]:
    """
    Run the LangGraph agent for a single user message and yield
    per-node status events so the frontend sees real progress
    (index check, model call, tool execution, answer generation)
    instead of a single blocking "thinking" state.
    """

    # Gemini is the default provider/model.
    resolved_model = model or "gemini-3.1-flash-lite"

    yield {"type": "agent_status", "status": "thinking"}

    graph = build_graph()

    initial_state = {
        "messages": [
            SystemMessage(content=AGENT_SYSTEM_PROMPT),
            HumanMessage(content=message),
        ],
        "repo_id": str(repo_id),
        "branch": branch,
        "is_indexed": False,
        "index_status": "",
        "index_hint": "",
        "tool_steps": 0,
        "max_steps": 6,
    }

    runtime_context = RuntimeContext(
        session_factory=AsyncSessionLocal,
        max_steps=6,
        model=resolved_model,
    )

    final_answer = ""

    # Stream per-node state updates from LangGraph.
    async for update in graph.astream(initial_state, context=runtime_context):
        for node_name, node_update in update.items():
            if node_name == "__end__":
                continue

            new_messages = (node_update or {}).get("messages", [])

            # Map each graph node to a frontend-facing status.
            if node_name == "check_index":
                yield {"type": "agent_status", "status": "thinking"}
            elif node_name == "call_model":
                yield {"type": "agent_status", "status": "thinking"}
            elif node_name == "tools":
                for m in new_messages:
                    if isinstance(m, ToolMessage):
                        yield {
                            "type": "agent_status",
                            "status": "executing_tool",
                            "tool": m.name or "tool",
                        }
            elif node_name == "increment_tool_steps":
                # Internal budget tracking — no user-facing status.
                pass
            elif node_name in ("finalize", "synthesize"):
                yield {"type": "agent_status", "status": "generating_answer"}

            # Track the latest assistant message content as the answer.
            for m in new_messages:
                if isinstance(m, AIMessage) and m.content:
                    final_answer = m.content

    answer = (final_answer or "").strip()
    if not answer:
        raise RuntimeError("Agent produced an empty answer")

    yield {"type": "agent_token", "content": answer}
    yield {"type": "agent_done", "answer": answer}
