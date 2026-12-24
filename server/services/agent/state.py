
from dataclasses import dataclass
from typing import Annotated
from typing_extensions import TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class AgentState(TypedDict):
    """
    Shared, checkpointable state of the LangGraph agent.
    """

    messages: Annotated[list[AnyMessage], add_messages]

    repo_id: str
    branch: str
    index_status: str
    index_hint: str
    max_steps: int

    is_indexed: bool
    tool_steps: int


@dataclass(slots=True)
class RuntimeContext:
    """
    Runtime dependencies shared with graph nodes and tools.
    """

    session_factory: async_sessionmaker[AsyncSession]
    max_steps: int = 8
    model: str | None = None