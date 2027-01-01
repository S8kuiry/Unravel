
import logging
from typing import Literal
from uuid import UUID
from sqlalchemy import select, func
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    RemoveMessage,
    ToolMessage
    
)
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.runtime import Runtime
from services.llm.gateway import LLMGateway
from services.context.token_counter import TokenCounter
from services.context.config import ContextConfig
from services.context.summarizer import ConversationSummarizer
from .state import AgentState, RuntimeContext
from .llm_adapter import (
    langchain_messages_to_groq,
    groq_response_to_ai_message,
)
from .tools import REPOSITORY_TOOLS
from models.github import RepoFile, RepoChunk
from langgraph.runtime import Runtime


logger = logging.getLogger(__name__)


_context_config = ContextConfig.from_env()
_token_counter = TokenCounter()


def _protected_tail_start(rest: list[dict]) -> int:
    """
    Return the index in ``rest`` where the protected tail begins.
    Protects the latest user message and any trailing assistant/tool messages
    so the current query and tool results are never truncated away.
    """
    for idx in range(len(rest) - 1, -1, -1):
        if rest[idx].get("role") == "user":
            return idx
    # If no user message exists, protect at least the last message.
    return max(0, len(rest) - 1)


def _group_into_turns(rest: list[dict]) -> list[list[dict]]:
    """
    Group a flat list of non-system messages into turns.
    Each turn starts at a user message and includes all subsequent
    assistant/tool messages until the next user message.
    """
    turns = []
    current = []
    for msg in rest:
        if msg.get("role") == "user" and current:
            turns.append(current)
            current = [msg]
        else:
            current.append(msg)
    if current:
        turns.append(current)
    return turns


async def _bound_messages(
    messages: list[dict],
    tools: list[dict] | None,
    budget: int,
    model: str | None = None,
) -> list[dict]:
    """
    Keep the request under ``budget`` tokens by:
    1. Summarizing older messages beyond the recent window via ConversationSummarizer.
    2. Dropping oldest messages before the protected tail (latest user + tool messages).
    Never drops the protected tail so Gemini always receives non-empty contents.
    """

    system = [m for m in messages if m.get("role") == "system"]
    rest = [m for m in messages if m.get("role") != "system"]

    if not rest:
        return system

    # Group into turns: each turn starts at a user message.
    turns = _group_into_turns(rest)
    current_turn = turns[-1] if turns else []
    history_turns = turns[:-1] if len(turns) > 1 else []

    # No history — single turn, return as-is.
    if not history_turns:
        return system + current_turn

    # Summarize the last N historical turns, drop older.
    recent_limit = _context_config.recent_turns
    to_summarize_turns = history_turns[-recent_limit:]
    to_drop_turns = history_turns[:-recent_limit] if len(history_turns) > recent_limit else []

    older_messages = [msg for turn in to_summarize_turns for msg in turn]

    summary = None
    if older_messages:
        try:
            groq_gateway = LLMGateway(provider="groq")
            for attempt in range(3):
                try:
                    summarizer = ConversationSummarizer(groq_gateway, _context_config)
                    summary = await summarizer.summarize(older_messages)
                    if summary:
                        break
                except Exception as exc:
                    logger.warning(
                        "Groq summarization attempt %d failed: %s", attempt + 1, exc
                    )
                    continue

            if not summary and model:
                fallback_gateway = LLMGateway.for_model(model)
                summarizer = ConversationSummarizer(fallback_gateway, _context_config)
                summary = await summarizer.summarize(older_messages, model=model)
        except Exception as exc:
            logger.warning("Failed to summarize older messages: %s", exc)

    # Build result system messages.
    result_system = list(system)
    if summary:
        result_system.append({
            "role": "system",
            "content": f"Summary of earlier conversation:\n{summary}",
        })
    else:
        # Summarization failed — keep raw messages from the N turns (droppable).
        to_drop_turns = to_summarize_turns + to_drop_turns

    # Dropping: only from older historical turns (beyond N).
    # Budget check excludes current turn and tool schemas.
    droppable = [msg for turn in to_drop_turns for msg in turn]
    while droppable and _token_counter.count_messages(result_system + droppable) > budget:
        droppable = droppable[1:]

    return result_system + droppable + current_turn


# ============================================================
# Repository indexing status
# ============================================================

INDEX_STATUS_HINTS = {
    "no_files": (
        "No synced file records exist for the selected branch. "
        "Use get_repository_structure and search_file_paths, "
        "which support GitHub fallback. Do not assume the "
        "repository is empty."
    ),

    "files_without_chunks": (
        "The branch file tree exists, but no indexed code chunks "
        "are available. Prefer file paths, repository structure, "
        "and direct file-reading tools. search_file_content may "
        "use its GitHub fallback."
    ),

    "chunks_without_embeddings": (
        "Code chunks exist, but none have embeddings. "
        "Vector-based semantic retrieval may be unavailable. "
        "Prefer file-reading tools and identifier-focused "
        "search_file_content queries. Treat empty semantic "
        "search results as inconclusive."
    ),

    "partially_embedded": (
        "The repository index is partially embedded. "
        "Search results may be incomplete. Combine repository "
        "search with file-path lookup and direct file reading."
    ),

    "embeddings_ready": "",
}


def _classify_index_status(
    has_files: bool,
    total_chunks: int,
    embedded_chunks: int,
) -> str:
    """
    Classify repository indexing readiness using
    the actual stored file and chunk records.
    """

    if not has_files:
        return "no_files"

    if total_chunks == 0:
        return "files_without_chunks"

    if embedded_chunks == 0:
        return "chunks_without_embeddings"

    if embedded_chunks < total_chunks:
        return "partially_embedded"

    return "embeddings_ready"


# ============================================================
# Repository index-checking node
# ============================================================

async def check_index(
    state: AgentState,
    runtime: Runtime[RuntimeContext],
) -> dict:
    """
    Check file-tree availability, chunk availability,
    and embedding readiness for the selected repository branch.

    Uses one database query with scalar subqueries.
    """

    repo_id = UUID(state["repo_id"])
    branch = state["branch"]

    # Check whether the selected branch has any synced files.
    has_files_query = (
        select(RepoFile.id)
        .where(
            RepoFile.repo_id == repo_id,
            RepoFile.branch == branch,
        )
        .exists()
    )

    # Count all stored chunks for this branch.
    total_chunks_query = (
        select(func.count())
        .select_from(RepoChunk)
        .where(
            RepoChunk.repo_id == repo_id,
            RepoChunk.branch == branch,
            RepoChunk.blob_sha
            == select(RepoFile.sha)
            .where(
                RepoFile.repo_id == RepoChunk.repo_id,
                RepoFile.branch == RepoChunk.branch,
                RepoFile.path == RepoChunk.path,
            )
            .scalar_subquery(),
        )
        .scalar_subquery()
    )

    # COUNT(column) excludes NULL values.
    # Therefore, this counts only chunks with embeddings.
    embedded_chunks_query = (
        select(func.count(RepoChunk.embedding))
        .select_from(RepoChunk)
        .where(
            RepoChunk.repo_id == repo_id,
            RepoChunk.branch == branch,
            RepoChunk.blob_sha
            == select(RepoFile.sha)
            .where(
                RepoFile.repo_id == RepoChunk.repo_id,
                RepoFile.branch == RepoChunk.branch,
                RepoFile.path == RepoChunk.path,
            )
            .scalar_subquery(),
        )
        .scalar_subquery()
    )

    statement = select(
        has_files_query.label("has_files"),
        total_chunks_query.label("total_chunks"),
        embedded_chunks_query.label("embedded_chunks"),
    )

    async with runtime.context.session_factory() as db:

        result = await db.execute(statement)
        row = result.one()

    has_files = bool(row.has_files)
    total_chunks = row.total_chunks
    embedded_chunks = row.embedded_chunks

    # Determine indexing status.
    index_status = _classify_index_status(
        has_files=has_files,
        total_chunks=total_chunks,
        embedded_chunks=embedded_chunks,
    )

    index_hint = INDEX_STATUS_HINTS[index_status]

    logger.info(
        "Repository index status | repo_id=%s branch=%s "
        "status=%s chunks=%d embedded=%d",
        repo_id,
        branch,
        index_status,
        total_chunks,
        embedded_chunks,
    )

    return {
        "is_indexed": total_chunks > 0,
        "index_status": index_status,
        "index_hint": index_hint,
        "max_steps": runtime.context.max_steps,
    }



# ============================================================
# 1. Convert LangGraph tools into Groq-compatible schemas
# ============================================================

GROQ_TOOL_SCHEMAS = [
    convert_to_openai_tool(repository_tool)
    for repository_tool in REPOSITORY_TOOLS
]


# ============================================================
# 2. Model node
# ============================================================

async def call_model(
    state: AgentState,
    runtime: Runtime[RuntimeContext],
) -> dict:
    """
    Send the current conversation to the selected model and return
    the assistant's response as an AIMessage.
    """

    groq_messages = langchain_messages_to_groq(
        state["messages"]
    )

    logger.info(
        "call_model: converted %d state messages into %d groq messages",
        len(state["messages"]),
        len(groq_messages),
    )

    # Bound the request so the token count stays under the TPM limit,
    # summarizing older history first and never dropping the latest user/tool turn.
    groq_messages = await _bound_messages(
        groq_messages,
        GROQ_TOOL_SCHEMAS,
        _context_config.max_input_tokens,
        model=runtime.context.model,
    )

    logger.info(
        "call_model: after bounding, %d groq messages remain",
        len(groq_messages),
    )

    # Safety guard: never send empty contents (or system-only messages) to the LLM.
    if not groq_messages or not any(m.get("role") != "system" for m in groq_messages):
        logger.warning(
            "call_model: groq_messages is empty after conversion "
            "(state had %d messages). Rebuilding from state.",
            len(state["messages"]),
        )
        for m in state["messages"]:
            # Handle both LangChain message objects and raw dicts.
            if isinstance(m, SystemMessage):
                groq_messages.append({"role": "system", "content": m.content})
            elif isinstance(m, HumanMessage):
                groq_messages.append({"role": "user", "content": m.content})
            elif isinstance(m, AIMessage):
                groq_messages.append({"role": "assistant", "content": m.content or ""})
            elif isinstance(m, ToolMessage):
                groq_messages.append({
                    "role": "tool",
                    "content": m.content,
                    "tool_call_id": m.tool_call_id,
                    "name": m.name or "tool",
                })
            elif isinstance(m, dict):
                role = m.get("role", "user")
                content = m.get("content", "")
                if role == "system":
                    groq_messages.append({"role": "system", "content": content})
                elif role == "user":
                    groq_messages.append({"role": "user", "content": content})
                elif role == "assistant":
                    groq_messages.append({"role": "assistant", "content": content})
                elif role == "tool":
                    groq_messages.append({
                        "role": "tool",
                        "content": content,
                        "tool_call_id": m.get("tool_call_id", ""),
                        "name": m.get("name", "tool"),
                    })

    if not groq_messages:
        raise RuntimeError(
            "Agent has no messages to send to the LLM "
            f"(state had {len(state['messages'])} messages)"
        )

    model = runtime.context.model
    gateway = LLMGateway.for_model(model)

    response = await gateway.generate(
        messages=groq_messages,
        model=model,
        tools=GROQ_TOOL_SCHEMAS,
        tool_choice="auto",
    )

    ai_message = groq_response_to_ai_message(response)

    logger.info(
        "Model response received | model=%s tool_calls=%d",
        model,
        len(ai_message.tool_calls),
    )

    return {
        "messages": [ai_message]
    }


# ============================================================
# 3. Conditional routing
# ============================================================

def route_after_model(
    state: AgentState,
) -> Literal["tools", "finalize", "synthesize"]:
    """
    Determine the next graph node using the latest AIMessage.
    """

    if not state["messages"]:
        raise RuntimeError("Agent message history is empty")

    last_message = state["messages"][-1]

    if not isinstance(last_message, AIMessage):
        raise RuntimeError(
            "Expected the last message to be an AIMessage"
        )

    # No tool calls: the model has finished.
    if not last_message.tool_calls:
        return "finalize"

    # Tool budget exhausted.
    if state["tool_steps"] >= state["max_steps"]:
        return "synthesize"

    # Execute requested tools.
    return "tools"

# ============================================================
# 4. Tool execution round counter
# ============================================================

def increment_tool_steps(state: AgentState) -> dict:
    """
    Increment once after a complete ToolNode execution.

    Multiple tools executed together count as one round.
    """

    return {
        "tool_steps": state["tool_steps"] + 1
    }


# ============================================================
# 5. Synthesis node
# ============================================================

async def synthesize(
    state: AgentState,
    runtime: Runtime[RuntimeContext],
) -> dict:
    """
    Generate a final answer without allowing further tool calls.
    The latest assistant tool-call request is removed because
    its tools were not executed.
    """

    if not state["messages"]:
        raise RuntimeError("Cannot synthesize without messages")

    last_message = state["messages"][-1]

    if not isinstance(last_message, AIMessage):
        raise RuntimeError(
            "Expected an AIMessage before synthesis"
        )

    if not last_message.tool_calls:
        raise RuntimeError(
            "Synthesis was called without a pending tool request"
        )

    if not last_message.id:
        raise RuntimeError(
            "Cannot remove tool-call message without a message ID"
        )

    synthesis_instruction = HumanMessage(
        content=(
            "You have reached the maximum tool execution budget. "
            "Do not request or execute any more tools. "
            "Answer using the repository evidence already available "
            "in the conversation. Clearly explain when evidence "
            "is insufficient."
        )
    )

    # Exclude the newest, unexecuted assistant tool request.
    messages_for_model = [
        *state["messages"][:-1],
        synthesis_instruction,
    ]

    groq_messages = langchain_messages_to_groq(
        messages_for_model
    )

    model = runtime.context.model
    gateway = LLMGateway.for_model(model)

    response = await gateway.generate(
        messages=groq_messages,
        model=model,
        # No tools are supplied here.
    )

    final_message = groq_response_to_ai_message(response)

    if final_message.tool_calls:
        raise RuntimeError(
            "Model requested tools during synthesis"
        )

    logger.info("Agent synthesis completed")

    # Remove the unexecuted tool request from graph history
    # and append the final answer.
    return {
        "messages": [
            RemoveMessage(id=last_message.id),
            final_message,
        ]
    }


# ============================================================
# 6. Final answer validation node
# ============================================================

def finalize(state: AgentState) -> dict:
    """
    Validate that the model produced a usable final answer.

    The final answer remains in the messages list.
    """

    if not state["messages"]:
        raise RuntimeError("Agent produced no messages")

    last_message = state["messages"][-1]

    if not isinstance(last_message, AIMessage):
        raise RuntimeError(
            "Final response is not an AIMessage"
        )

    if last_message.tool_calls:
        raise RuntimeError(
            "Agent attempted to finish with pending tool calls"
        )

    answer = last_message.content

    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("Agent produced an empty answer")

    logger.info("Agent produced final answer")

    return {}
