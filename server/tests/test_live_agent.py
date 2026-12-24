"""
Live agent test — real LLM call, real repository, selectable provider.

Usage (from the `server` directory):
    ./venv/bin/python tests/test_live_agent.py [groq|gemini] ["your query"]

Examples:
    ./venv/bin/python tests/test_live_agent.py groq
    ./venv/bin/python tests/test_live_agent.py gemini "How does check_index work?"
    LLM_PROVIDER=gemini ./venv/bin/python tests/test_live_agent.py

The provider is applied BEFORE the agent modules are imported, because
services/agent/nodes.py creates its LLMGateway at import time and LLMGateway
reads the provider from the LLM_PROVIDER environment variable.
"""

import asyncio
import os
import sys
from uuid import UUID

# Make the `server` directory importable regardless of the current working dir.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 1. Resolve provider + query from CLI args / env BEFORE importing the agent.
PROVIDER = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("LLM_PROVIDER", "gemini")).strip().lower()
QUERY = sys.argv[2] if len(sys.argv) > 2 else "Explain me the codebase and tell me whast the project about"

if PROVIDER not in ("groq", "gemini"):
    print(f"Unsupported provider: {PROVIDER!r}. Use 'groq' or 'gemini'.")
    raise SystemExit(1)

# Map the chosen provider to its default chat model (catalog is the source of truth).
from services.llm.catalog import provider_for_model  # noqa: E402
MODEL_ID = "openai/gpt-oss-20b" if PROVIDER == "groq" else "gemini-3.1-flash-lite"
assert provider_for_model(MODEL_ID) == PROVIDER

# 2. Imports happen after the provider is set.
from sqlalchemy import select  # noqa: E402

from langchain_core.messages import AIMessage, ToolMessage  # noqa: E402

from db.database import AsyncSessionLocal  # noqa: E402
from models.conversation import Conversation,Message
from models.github import Repository ,RepoBlob,RepoChunk # noqa: E402
from prompts.agent_prompts import AGENT_SYSTEM_PROMPT  # noqa: E402
from services.agent.graph import build_graph  # noqa: E402
from services.agent.state import RuntimeContext  # noqa: E402
import services.agent.nodes as agent_nodes  # noqa: E402


async def main() -> None:
    print("=" * 70)
    print(f"PROVIDER : {PROVIDER}")
    print(f"MODEL    : {MODEL_ID}")
    print(f"QUERY    : {QUERY}")
    print("=" * 70)

    # 1. Pick a real repository to test against.
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Repository.id, Repository.default_branch).limit(1)
        )
        repository = result.one_or_none()

    if repository is None:
        print("No repository found. Sync a repository first.")
        return

    repo_id = repository.id
    branch = repository.default_branch

    print(f"REPO     : {repo_id}")
    print(f"BRANCH   : {branch}")
    print("-" * 70)

    # 2. Build and run the graph with the real LLM.
    graph = build_graph()

    initial_state = {
        "messages": [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": QUERY},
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
        model=MODEL_ID,
    )

    final_state = await graph.ainvoke(initial_state, context=runtime_context)

    # 3. Report what happened.
    messages = final_state["messages"]

    tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
    final_message = messages[-1]

    print(f"INDEX STATUS   : {final_state['index_status']}")
    print(f"TOOL ROUNDS    : {final_state['tool_steps']}")
    print(f"TOOL CALLS     : {len(tool_messages)}")

    for index, tool_message in enumerate(tool_messages, start=1):
        preview = (tool_message.content or "")[:120].replace("\n", " ")
        print(f"  [{index}] {tool_message.name}: {preview}...")

    print("-" * 70)
    print("FINAL ANSWER")
    print("-" * 70)

    if isinstance(final_message, AIMessage):
        print(final_message.content)
    else:
        print(f"Unexpected final message type: {type(final_message).__name__}")

    print("=" * 70)
    print("LIVE AGENT TEST COMPLETE")


if __name__ == "__main__":
    asyncio.run(main())