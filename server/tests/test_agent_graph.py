
import asyncio

from types import SimpleNamespace
from models.conversation import (Conversation,Message)

from sqlalchemy import select

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from db.database import AsyncSessionLocal
from models.github import Repository

from prompts.agent_prompts import AGENT_SYSTEM_PROMPT

from services.agent.graph import build_graph
from services.agent.state import RuntimeContext

import services.agent.nodes as agent_nodes


async def main():

    # --------------------------------------------------------
    # 1. Find an existing repository to test against
    # --------------------------------------------------------

    async with AsyncSessionLocal() as db:

        result = await db.execute(
            select(
                Repository.id,
                Repository.default_branch,
            ).limit(1)
        )

        repository = result.one_or_none()

    if repository is None:
        print("No repository found. Add/sync a repository first.")
        return

    repo_id = repository.id
    branch = repository.default_branch

    print("Testing repository:", repo_id)
    print("Testing branch:", branch)

    # --------------------------------------------------------
    # 2. Mock the Groq response
    # --------------------------------------------------------

    model_call_count = 0

    async def fake_generate(
        *,
        messages,
        tools=None,
        tool_choice=None,
        **kwargs,
    ):

        nonlocal model_call_count

        model_call_count += 1

        print(f"\nMock LLM call #{model_call_count}")

        # First response: request a repository tool.
        if model_call_count == 1:

            return SimpleNamespace(
                content=None,
                tool_calls=[
                    SimpleNamespace(
                        id="test-call-001",
                        function=SimpleNamespace(
                            name="get_repository_structure",
                            arguments="{}",
                        ),
                    )
                ],
            )

        # Second response: produce the final answer.
        if model_call_count == 2:

            assert any(
                message.get("role") == "tool"
                for message in messages
            ), "Tool result was not returned to the LLM"

            return SimpleNamespace(
                content=(
                    "Repository structure was retrieved "
                    "successfully."
                ),
                tool_calls=None,
            )

        raise AssertionError("Unexpected additional LLM call")

    # --------------------------------------------------------
    # 3. Temporarily replace the actual LLM method
    # --------------------------------------------------------

    original_generate = agent_nodes.llm.generate

    agent_nodes.llm.generate = fake_generate

    try:

        # ----------------------------------------------------
        # 4. Build the graph
        # ----------------------------------------------------

        graph = build_graph()

        # ----------------------------------------------------
        # 5. Prepare initial graph state
        # ----------------------------------------------------

        initial_state = {
            "messages": [
                SystemMessage(content=AGENT_SYSTEM_PROMPT),
                HumanMessage(
                    content="Inspect the repository structure."
                ),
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
        )

        # ----------------------------------------------------
        # 6. Execute the complete graph
        # ----------------------------------------------------

        print("\nStarting graph execution...\n")

        final_state = await graph.ainvoke(
            initial_state,
            context=runtime_context,
        )

        # ----------------------------------------------------
        # 7. Verify execution results
        # ----------------------------------------------------

        messages = final_state["messages"]

        final_message = messages[-1]

        assert isinstance(final_message, AIMessage)

        assert final_message.content == (
            "Repository structure was retrieved successfully."
        )

        tool_messages = [
            message
            for message in messages
            if isinstance(message, ToolMessage)
        ]

        assert len(tool_messages) == 1

        assert model_call_count == 2

        assert final_state["tool_steps"] == 1

        print("Index status:", final_state["index_status"])
        print("Model calls:", model_call_count)
        print("Tool executions:", len(tool_messages))
        print("Tool output:", tool_messages[0].content[:500])
        print("Tool rounds:", final_state["tool_steps"])
        print("Final answer:", final_message.content)

        print("\nALL GRAPH EXECUTION TESTS PASSED!")

    finally:

        # Restore the original LLM method.
        agent_nodes.llm.generate = original_generate


if __name__ == "__main__":
    asyncio.run(main())
