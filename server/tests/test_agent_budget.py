
import asyncio

from types import SimpleNamespace

from sqlalchemy import select

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from models.conversation import (Conversation,Message)

from db.database import AsyncSessionLocal
from models.github import Repository
from prompts.agent_prompts import AGENT_SYSTEM_PROMPT

from services.agent.graph import build_graph
from services.agent.state import RuntimeContext

import services.agent.nodes as agent_nodes


async def main():

    # Find an actual repository.
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(
                Repository.id,
                Repository.default_branch,
            ).limit(1)
        )
        repository = result.one_or_none()

    if repository is None:
        print("No repository available.")
        return

    model_calls = 0

    async def fake_generate(
        messages,
        tools=None,
        tool_choice=None,
        **kwargs,
    ):
        nonlocal model_calls
        model_calls += 1

        # First call: LLM requests another tool.
        if model_calls == 1:
            return SimpleNamespace(
                content=None,
                tool_calls=[
                    SimpleNamespace(
                        id="budget-test-001",
                        function=SimpleNamespace(
                            name="search_repository",
                            arguments='{"query": "authentication"}',
                        ),
                    )
                ],
            )

        # Second call: synthesis without tools.
        if model_calls == 2:

            assert tools is None, (
                "Synthesis must not receive tools"
            )

            assert not any(
                message.get("tool_calls")
                for message in messages
            ), "Unexecuted tool request remained in synthesis history"

            assert "maximum tool execution budget" in (
                messages[-1]["content"].lower()
            )

            return SimpleNamespace(
                content=(
                    "The available repository evidence is insufficient "
                    "to answer every part of the question."
                ),
                tool_calls=None,
            )

        raise AssertionError("Unexpected LLM invocation")

    original_generate = agent_nodes.llm.generate
    agent_nodes.llm.generate = fake_generate

    try:
        graph = build_graph()

        initial_state = {
            "messages": [
                SystemMessage(content=AGENT_SYSTEM_PROMPT),
                HumanMessage(
                    content="Explain the authentication implementation."
                ),
            ],
            "repo_id": str(repository.id),
            "branch": repository.default_branch,
            "is_indexed": False,
            "index_status": "",
            "index_hint": "",
            "tool_steps": 8,
            "max_steps": 8,
        }

        result = await graph.ainvoke(
            initial_state,
            context=RuntimeContext(
                session_factory=AsyncSessionLocal,
                max_steps=8,
            ),
        )

        tool_messages = [
            message
            for message in result["messages"]
            if isinstance(message, ToolMessage)
        ]

        final_message = result["messages"][-1]

        assert isinstance(final_message, AIMessage)
        assert not final_message.tool_calls
        assert len(tool_messages) == 0
        assert model_calls == 2
        assert result["tool_steps"] == 8

        print("Budget exhaustion: SUCCESS")
        print("Synthesis without tools: SUCCESS")
        print("No unexecuted tool calls: SUCCESS")
        print("No additional tool executions: SUCCESS")
        print("Final answer:", final_message.content)

        print("\nALL BUDGET TESTS PASSED!")

    finally:
        agent_nodes.llm.generate = original_generate


if __name__ == "__main__":
    asyncio.run(main())
