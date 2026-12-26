
import json
import logging
from typing import AsyncGenerator
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from utils.formatter import format_tool_result
from services.llm.gateway import LLMGateway
from services.agent.graph import build_graph
from services.agent.state import RuntimeContext
from db.database import AsyncSessionLocal
from tools.definitions import AVAILABLE_TOOLS
from tools.repository_tools import (
    search_repository,
    get_repository_structure,
    search_file_paths,
    search_file_content,
    read_file,
    read_file_range,
    read_multiple_files,
    find_references,
)
from prompts.agent_prompts import AGENT_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 3

       

      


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
    the same event stream the WebSocket/SSE callers expect.
    """

    # Gemini is the default provider/model.
    resolved_model = model or "gemini-3.1-flash-lite"

    yield {"type": "agent_status", "status": "thinking"}

    graph = build_graph()

    initial_state = {
        "messages": [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": message},
        ],
        "repo_id": str(repo_id),
        "branch": branch,
        "is_indexed": False,
        "index_status": "",
        "index_hint": "",
        "tool_steps": 0,
        "max_steps": 8,
    }

    runtime_context = RuntimeContext(
        session_factory=AsyncSessionLocal,
        max_steps=8,
        model=resolved_model,
    )

    final_state = await graph.ainvoke(
        initial_state,
        context=runtime_context,
    )

    messages = final_state.get("messages", [])
    final_message = messages[-1] if messages else None
    answer = getattr(final_message, "content", "") or ""
    if not isinstance(answer, str):
        answer = str(answer)
    answer = answer.strip()

    if not answer:
        raise RuntimeError("Agent produced an empty answer")

    yield {"type": "agent_token", "content": answer}
    yield {"type": "agent_done", "answer": answer}
