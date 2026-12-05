from uuid import UUID
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from models.github import RepoFile, Repository, RepoChunk, RepoBlob
from services.search.hybrid_search import hybrid_search
from services.embedding_service import embed_search_query
from .tool_helper import (
    _build_structure_response,
    _fetch_github_tree_paths,
    _get_repo_owner_name,
    _get_repo_blob_content,
    _fetch_file_from_github,
    _add_context_lines,
    RRF_K,
    _keyword_search_chunks,
    _semantic_search_chunks,
    _fallback_search_file_content,
    _get_file_content,
    _slice_file_content,
    _build_read_response,
    DEFAULT_READ_LIMIT,
    MAX_READ_LINES,
)

NOT_INDEXED_ERROR = (
    "The repository hasn't been indexed yet. Please wait until "
    "indexing is complete and try again, as I am unable to get "
    "information right now."
)

# Cap path-search results to keep broad substring matches (e.g. ".py") from flooding context
MAX_PATH_SEARCH_RESULTS = 50

# File content search constants
MAX_FILE_SEARCH_RESULTS = 20
DEFAULT_CONTEXT_LINES = 5


async def search_repository(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    query: str,
    limit: int = 5,
):
    results = await hybrid_search(
        db=db,
        repo_id=repo_id,
        branch=branch,
        query=query,
        limit=limit,
    )
    return [
        {
            "path": item["chunk"].path,
            "name": item["chunk"].name,
            "start_line": item["chunk"].start_line,
            "end_line": item["chunk"].end_line,
            "content": item["chunk"].content,
            "score": item["score"],
        }
        for item in results
    ]


# Fix folder-tree and directory questions
async def get_repository_structure(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str | None = None,
) -> dict:
    prefix = (path or "").strip().strip("/")

    # 1. Primary path: read indexed/synced file paths from DB
    result = await db.execute(
        select(RepoFile.path)
        .where(
            RepoFile.repo_id == repo_id,
            RepoFile.branch == branch,
        )
        .order_by(RepoFile.path)
    )
    all_paths = list(result.scalars().all())

    if all_paths:
        return _build_structure_response(
            all_paths=all_paths,
            branch=branch,
            prefix=prefix,
        )

    # 2. Fallback: fetch tree directly from GitHub without user auth
    repo_result = await db.execute(
        select(Repository.owner, Repository.name).where(Repository.id == repo_id)
    )
    repo_row = repo_result.one_or_none()

    if repo_row:
        owner, repo = repo_row
        github_paths = await _fetch_github_tree_paths(owner, repo, branch)
        if github_paths is not None:
            return _build_structure_response(
                all_paths=github_paths,
                branch=branch,
                prefix=prefix,
            )

    return {"error": NOT_INDEXED_ERROR}


async def search_file_paths(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    query: str,
) -> dict:
    """Find repository file paths matching a case-insensitive substring (DB first, GitHub tree fallback)."""
    cleaned = query.strip()

    # 1. Check if this branch is synced in DB
    branch_exists = await db.execute(
        select(RepoFile.id)
        .where(
            RepoFile.repo_id == repo_id,
            RepoFile.branch == branch,
        )
        .limit(1)
    )
    is_synced = branch_exists.scalar_one_or_none() is not None

    if is_synced:
        result = await db.execute(
            select(RepoFile.path)
            .where(
                RepoFile.repo_id == repo_id,
                RepoFile.branch == branch,
                RepoFile.path.icontains(cleaned, autoescape=True),
            )
            .order_by(RepoFile.path)
            .limit(MAX_PATH_SEARCH_RESULTS)
        )
        matches = list(result.scalars().all())
        return {
            "branch": branch,
            "query": cleaned,
            "count": len(matches),
            "files": matches,
        }

    # 2. Fallback: fetch tree from GitHub using owner/name from Repository
    repo_result = await db.execute(
        select(Repository.owner, Repository.name).where(Repository.id == repo_id)
    )
    repo_row = repo_result.one_or_none()

    if repo_row:
        owner, repo = repo_row
        github_paths = await _fetch_github_tree_paths(owner, repo, branch)
        if github_paths is not None:
            needle = cleaned.lower()
            gh_matches = [p for p in github_paths if needle in p.lower()][
                :MAX_PATH_SEARCH_RESULTS
            ]
            return {
                "branch": branch,
                "query": cleaned,
                "count": len(gh_matches),
                "files": gh_matches,
            }

    return {"error": NOT_INDEXED_ERROR}


async def search_file_content(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str,
    query: str,
    mode: str = "hybrid",
    limit: int = 10,
    context_lines: int = DEFAULT_CONTEXT_LINES,
) -> dict:
    """
    Hybrid search within a single file using indexed chunks.

    Combines:
    - Keyword search (tsvector full-text + trigram on symbol names)
    - Semantic search (vector similarity on chunk embeddings)

    Results fused with RRF and returned with line numbers and context.
    """
    query = query.strip()
    if not query:
        return {"error": "Query cannot be empty"}

    # 1. Get all chunks for this file on this branch
    chunks_result = await db.execute(
        select(RepoChunk).where(
            RepoChunk.repo_id == repo_id,
            RepoChunk.branch == branch,
            RepoChunk.path == path,
        ).order_by(RepoChunk.chunk_index)
    )
    chunks = chunks_result.scalars().all()

    if not chunks:
        # File not indexed yet - fallback to on-the-fly search
        return await _fallback_search_file_content(
            db, repo_id, branch, path, query, mode, limit, context_lines
        )

    total_chunks = len(chunks)
    fetch_limit = min(limit * 3, total_chunks)

    # 2. Keyword search (full-text + trigram on chunks for this file)
    keyword_results = await _keyword_search_chunks(db, repo_id, branch, path, query, fetch_limit)

    # 3. Semantic search (vector on chunks for this file)
    semantic_results = await _semantic_search_chunks(db, repo_id, branch, path, query, fetch_limit)

    # 4. RRF Fusion
    fused = {}

    def add_results(results, source_type):
        for rank, (chunk, score) in enumerate(results, 1):
            key = (chunk.repo_id, chunk.branch, chunk.path, chunk.chunk_index)
            if key not in fused:
                fused[key] = {"chunk": chunk, "score": 0.0, "sources": []}
            fused[key]["score"] += 1 / (RRF_K + rank)
            fused[key]["sources"].append(source_type)

    add_results(keyword_results, "keyword")
    add_results(semantic_results, "semantic")

    # Sort by fused score
    ranked = sorted(fused.values(), key=lambda x: x["score"], reverse=True)
    top_results = ranked[:limit]

    # 5. Get full file content for context
    full_content = None
    for item in top_results:
        chunk = item["chunk"]
        if full_content is None:
            full_content = await _get_repo_blob_content(db, repo_id, branch, path)
            if full_content is None:
                owner_name = await _get_repo_owner_name(db, repo_id)
                if owner_name:
                    owner, repo = owner_name
                    full_content = await _fetch_file_from_github(owner, repo, branch, path)

    if full_content is None:
        full_content = ""

    lines = full_content.splitlines(keepends=True)
    total_lines = len(lines)

    # 6. Build results with context
    results = []
    for item in top_results:
        chunk = item["chunk"]
        adj_start, adj_end, content_with_context = _add_context_lines(
            lines, chunk.start_line, chunk.end_line, context_lines
        )
        results.append({
            "chunk_index": chunk.chunk_index,
            "name": chunk.name,
            "start_line": adj_start,
            "end_line": adj_end,
            "content": content_with_context,
            "score": round(item["score"], 4),
            "match_type": "|".join(item["sources"]),
        })

    return {
        "path": path,
        "total_chunks": total_chunks,
        "total_lines": total_lines,
        "mode_used": mode,
        "results": results,
    }


# ============================================================
# File Read Tools
# ============================================================

async def read_file(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str,
    offset_lines: int = 0,
    limit_lines: int = DEFAULT_READ_LIMIT,
) -> dict:
    """
    Read a file with pagination (offset/limit).
    Use for reading entire small files or paging through large files.
    """
    if not path or not path.strip():
        return {"error": "Path is required"}

    path = path.strip()
    
    if offset_lines < 0:
        return {"error": "offset_lines must be >= 0"}
    if limit_lines < 1 or limit_lines > MAX_READ_LINES:
        return {"error": f"limit_lines must be between 1 and {MAX_READ_LINES}"}

    content, total_lines = await _get_file_content(db, repo_id, branch, path)
    if content is None:
        return {"error": f"File not found: {path}"}

    start_line, end_line, sliced, truncated = _slice_file_content(
        content, offset_lines=offset_lines, limit_lines=limit_lines
    )

    return _build_read_response(path, start_line, end_line, total_lines, sliced, truncated)


async def read_file_range(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str,
    start_line: int,
    end_line: int,
) -> dict:
    """
    Read an exact line range from a file.
    Use when you have precise line numbers (e.g., from search_file_content results).
    """
    if not path or not path.strip():
        return {"error": "Path is required"}

    path = path.strip()
    
    if start_line < 1:
        return {"error": "start_line must be >= 1"}
    if end_line < start_line:
        return {"error": "end_line must be >= start_line"}

    content, total_lines = await _get_file_content(db, repo_id, branch, path)
    if content is None:
        return {"error": f"File not found: {path}"}

    actual_start, actual_end, sliced, truncated = _slice_file_content(
        content, start_line=start_line, end_line=end_line
    )

    return _build_read_response(path, actual_start, actual_end, total_lines, sliced, truncated)


async def read_multiple_files(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    paths: list[str],
    mode: str = "read",
    query: str | None = None,
    offset_lines: int = 0,
    limit_lines: int = DEFAULT_READ_LIMIT,
    start_line: int | None = None,
    end_line: int | None = None,
    context_lines: int = 5,
    limit: int = 10,
) -> dict:
    """
    Batch read or search multiple files in one call.
    
    Modes:
    - "read": Paginated read of each file (uses offset_lines/limit_lines)
    - "read_range": Exact line range read (uses start_line/end_line)
    - "search": Search each file for query (uses search_file_content)
    """
    if not paths:
        return {"error": "paths array is required", "results": [], "errors": {}}

    if mode not in ("read", "read_range", "search"):
        return {"error": "mode must be 'read', 'read_range', or 'search'", "results": [], "errors": {}}

    if mode == "search" and (not query or not query.strip()):
        return {"error": "query is required for search mode", "results": [], "errors": {}}

    results = []
    errors = {}

    for path in paths:
        try:
            if mode == "read":
                result = await read_file(
                    db, repo_id, branch, path,
                    offset_lines=offset_lines,
                    limit_lines=limit_lines,
                )
            elif mode == "read_range":
                if start_line is None or end_line is None:
                    errors[path] = "start_line and end_line required for read_range mode"
                    continue
                result = await read_file_range(
                    db, repo_id, branch, path,
                    start_line=start_line,
                    end_line=end_line,
                )
            else:  # search
                result = await search_file_content(
                    db, repo_id, branch, path,
                    query=query.strip(),
                    mode="hybrid",
                    limit=limit,
                    context_lines=context_lines,
                )
            
            if "error" in result:
                errors[path] = result["error"]
            else:
                results.append({"path": path, "mode": mode, **result})
        except Exception as e:
            errors[path] = str(e)

    return {"results": results, "errors": errors}


