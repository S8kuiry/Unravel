
import logging
from typing import Any, Awaitable, Callable
from uuid import UUID

from langchain_core.tools import tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.prebuilt import ToolRuntime

from services.agent.state import RuntimeContext,AgentState
from tools.repository_tools import (
    search_repository as _search_repository,
    get_repository_structure as _get_repository_structure,
    search_file_paths as _search_file_paths,
    search_file_content as _search_file_content,
    read_file as _read_file,
    read_file_range as _read_file_range,
    read_multiple_files as _read_multiple_files,
    find_references as _find_references,
    get_index_status as _get_index_status,
)
from utils.formatter import format_tool_result


logger = logging.getLogger(__name__)


# ============================================================
# Shared helpers
# ============================================================

def _validate_int(
    name: str,
    value: Any,
    minimum: int,
    maximum: int | None = None,
) -> None:
    """Validate an integer argument and its allowed range."""

    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")

    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")

    if maximum is not None and value > maximum:
        raise ValueError(
            f"{name} must be <= {maximum}"
        )


async def _execute_repository_tool(
    runtime: ToolRuntime[RuntimeContext, AgentState],
    operation: Callable[..., Awaitable[Any]],
    **kwargs: Any,
) -> str:
    """
    Execute an existing repository tool using an independent
    database session.
    """

    context = runtime.context

    if not isinstance(context, RuntimeContext):
        raise RuntimeError("Invalid agent runtime context")

    state = runtime.state

    try:
        repo_id = UUID(state["repo_id"])
        branch = state["branch"]

        if not isinstance(branch, str) or not branch.strip():
            raise ValueError("Invalid repository branch in agent state")

    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"Invalid repository information in agent state: {exc}"
        ) from exc

    try:
        async with context.session_factory() as db:

            result = await operation(
                db=db,
                repo_id=repo_id,
                branch=branch,
                **kwargs,
            )

        return format_tool_result(result)

    except Exception:
        logger.exception(
            "Repository tool execution failed: %s",
            operation.__name__,
        )

        raise RuntimeError("Tool execution failed") from None


# ============================================================
# 1. Search repository
# ============================================================

@tool
async def search_repository(
    query: str,
    runtime: ToolRuntime[RuntimeContext, AgentState],
) -> str:
    """
    Search the repository for relevant code, functions, files, and
    implementation details. Use for broad questions when the relevant
    file is unknown.
    """

    if not query or not query.strip():
        raise ValueError("A non-empty query is required")

    return await _execute_repository_tool(
        runtime,
        _search_repository,
        query=query.strip(),
    )


# ============================================================
# 2. Get repository structure
# ============================================================

@tool
async def get_repository_structure(
    runtime: ToolRuntime[RuntimeContext, AgentState],
    path: str | None = None,
) -> str:
    """
    Inspect the repository folder structure and list files.
    Optionally provide a directory path to inspect.
    """

    if path is not None and not isinstance(path, str):
        raise ValueError("path must be a string")

    return await _execute_repository_tool(
        runtime,
        _get_repository_structure,
        path=path.strip() if path else None,
    )


# ============================================================
# 3. Search file paths
# ============================================================

@tool
async def search_file_paths(
    query: str,
    runtime: ToolRuntime[RuntimeContext, AgentState],
) -> str:
    """
    Find files by filename, extension, or partial path.
    Useful for locating a file without reading its contents.
    """

    if not query or not query.strip():
        raise ValueError("A non-empty query is required")

    return await _execute_repository_tool(
        runtime,
        _search_file_paths,
        query=query.strip(),
    )


# ============================================================
# 4. Search file content
# ============================================================

@tool
async def search_file_content(
    path: str,
    query: str,
    runtime: ToolRuntime[RuntimeContext, AgentState],
    limit: int = 10,
    context_lines: int = 5,
) -> str:
    """
    Search within a specific repository file for code,
    identifiers, symbols, or patterns using keyword and semantic search.
    """

    if not path or not path.strip():
        raise ValueError("A non-empty path is required")

    if not query or not query.strip():
        raise ValueError("A non-empty query is required")

    _validate_int("limit", limit, 1, 50)
    _validate_int("context_lines", context_lines, 0, 20)

    return await _execute_repository_tool(
        runtime,
        _search_file_content,
        path=path.strip(),
        query=query.strip(),
        limit=limit,
        context_lines=context_lines,
    )


# ============================================================
# 5. Read file
# ============================================================

@tool
async def read_file(
    path: str,
    runtime: ToolRuntime[RuntimeContext, AgentState],
    offset_lines: int = 0,
    limit_lines: int = 500,
) -> str:
    """
    Read a repository file with pagination.
    Use for small files or paging through large files.
    """

    if not path or not path.strip():
        raise ValueError("A non-empty path is required")

    _validate_int("offset_lines", offset_lines, 0)
    _validate_int("limit_lines", limit_lines, 1, 2000)

    return await _execute_repository_tool(
        runtime,
        _read_file,
        path=path.strip(),
        offset_lines=offset_lines,
        limit_lines=limit_lines,
    )


# ============================================================
# 6. Read file range
# ============================================================

@tool
async def read_file_range(
    path: str,
    start_line: int,
    end_line: int,
    runtime: ToolRuntime[RuntimeContext, AgentState],
) -> str:
    """
    Read an exact line range from a repository file.
    Use when precise line numbers are already known.
    """

    if not path or not path.strip():
        raise ValueError("A non-empty path is required")

    _validate_int("start_line", start_line, 1)
    _validate_int("end_line", end_line, start_line)

    return await _execute_repository_tool(
        runtime,
        _read_file_range,
        path=path.strip(),
        start_line=start_line,
        end_line=end_line,
    )


# ============================================================
# 7. Read multiple files
# ============================================================

@tool
async def read_multiple_files(
    paths: list[str],
    runtime: ToolRuntime[RuntimeContext, AgentState],
    mode: str = "read",
    query: str | None = None,
    offset_lines: int = 0,
    limit_lines: int = 500,
    start_line: int | None = None,
    end_line: int | None = None,
    context_lines: int = 5,
    limit: int = 10,
) -> str:
    """
    Read or search multiple repository files in one call.
    Modes: read (paginated), read_range (exact lines), search (per-file query).
    """

    if not isinstance(paths, list) or not paths:
        raise ValueError("paths must be a non-empty array")

    if not all(isinstance(p, str) and p.strip() for p in paths):
        raise ValueError("All paths must be non-empty strings")

    if mode not in ("read", "read_range", "search"):
        raise ValueError(
            "mode must be 'read', 'read_range', or 'search'"
        )

    if mode == "search":
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query is required for search mode")

    elif mode == "read_range":
        if start_line is None or end_line is None:
            raise ValueError(
                "start_line and end_line are required for read_range mode"
            )

        _validate_int("start_line", start_line, 1)
        _validate_int("end_line", end_line, start_line)

    _validate_int("offset_lines", offset_lines, 0)
    _validate_int("limit_lines", limit_lines, 1, 2000)
    _validate_int("context_lines", context_lines, 0, 20)
    _validate_int("limit", limit, 1, 50)

    return await _execute_repository_tool(
        runtime,
        _read_multiple_files,
        paths=[p.strip() for p in paths],
        mode=mode,
        query=query.strip() if query else None,
        offset_lines=offset_lines,
        limit_lines=limit_lines,
        start_line=start_line,
        end_line=end_line,
        context_lines=context_lines,
        limit=limit,
    )


# ============================================================
# 8. Find references
# ============================================================

@tool
async def find_references(
    symbol: str,
    runtime: ToolRuntime[RuntimeContext, AgentState],
    path: str | None = None,
    limit: int = 30,
) -> str:
    """
    Find where a symbol is used across the repository.
    Useful for finding function calls, imports, and cross-file references.
    """

    if not symbol or not symbol.strip():
        raise ValueError("A non-empty symbol is required")

    if path is not None and not isinstance(path, str):
        raise ValueError("path must be a string")

    _validate_int("limit", limit, 1, 100)

    return await _execute_repository_tool(
        runtime,
        _find_references,
        symbol=symbol.strip(),
        path=path.strip() if path else None,
        limit=limit,
    )


# ============================================================
# 9. Get index status
# ============================================================

@tool
async def get_index_status(
    runtime: ToolRuntime[RuntimeContext, AgentState],
) -> str:
    """
    Get the indexing status of the current repository branch.
    Returns whether the repo is indexed, total files, total chunks,
    embedded chunks, pending chunks, and readiness status.
    Use before relying on semantic search results.
    """

    return await _execute_repository_tool(
        runtime,
        _get_index_status,
    )


# ============================================================
# Tool registry
# ============================================================

REPOSITORY_TOOLS = [
    search_repository,
    get_repository_structure,
    search_file_paths,
    search_file_content,
    read_file,
    read_file_range,
    read_multiple_files,
    find_references,
    get_index_status,
]


# Generate OpenAI-compatible schemas directly from the tools.
# This replaces the need to manually maintain a second
# set of tool definitions.

OPENAI_TOOLS = [
    convert_to_openai_tool(repository_tool)
    for repository_tool in REPOSITORY_TOOLS
]
