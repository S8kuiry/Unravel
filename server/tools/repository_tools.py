from uuid import UUID
from sqlalchemy import and_, select, func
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
    _keyword_search_chunks,
    _semantic_search_chunks,
    _fallback_search_file_content,
    _get_file_content,
    _slice_file_content,
    _build_read_response,
    DEFAULT_READ_LIMIT,
    MAX_READ_LINES,
    _identify_search_type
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
    limit: int = 10,
    context_lines: int = DEFAULT_CONTEXT_LINES,
) -> dict:
    """
    Search inside a specific repository file.

    Automatically selects one retrieval strategy:

        keyword:
            Identifier and lexical search.

        semantic:
            Embedding-based similarity search.

    Returns the original indexed chunk content directly.

    No hybrid search, RRF fusion, or additional full-file retrieval.
    """

    # --------------------------------------------------------
    # STEP 1: Validate query and parameters
    # --------------------------------------------------------

    query = query.strip()

    if not query:
        return {"error": "Query cannot be empty"}

    limit = max(
        1,
        min(limit, MAX_FILE_SEARCH_RESULTS),
    )

    # --------------------------------------------------------
    # STEP 2: Identify search strategy
    # --------------------------------------------------------

    search_type = _identify_search_type(query)

    # --------------------------------------------------------
    # STEP 3: Count indexed chunks for this file
    # --------------------------------------------------------

    count_stmt = (
        select(func.count())
        .select_from(RepoChunk)
        .join(
            RepoFile,
            and_(
                RepoFile.repo_id == RepoChunk.repo_id,
                RepoFile.branch == RepoChunk.branch,
                RepoFile.path == RepoChunk.path,
                RepoFile.sha == RepoChunk.blob_sha,
            ),
        )
        .where(
            RepoChunk.repo_id == repo_id,
            RepoChunk.branch == branch,
            RepoChunk.path == path,
        )
    )

    count_result = await db.execute(count_stmt)
    total_chunks = count_result.scalar_one()

    # --------------------------------------------------------
    # STEP 4: Handle files without indexed chunks
    # --------------------------------------------------------

    if total_chunks == 0:

        return await _fallback_search_file_content(
            db=db,
            repo_id=repo_id,
            branch=branch,
            path=path,
            query=query,
            search_type=search_type,
            limit=limit,
            context_lines=context_lines,
        )

    # Retrieve additional candidates before selecting final results.
    fetch_limit = min(
        limit * 3,
        total_chunks,
    )

    # --------------------------------------------------------
    # STEP 5: Execute selected retrieval strategy
    # --------------------------------------------------------

    if search_type == "keyword":

        candidates = await _keyword_search_chunks(
            db=db,
            repo_id=repo_id,
            branch=branch,
            path=path,
            query=query,
            limit=fetch_limit,
        )

    else:

        candidates = await _semantic_search_chunks(
            db=db,
            repo_id=repo_id,
            branch=branch,
            path=path,
            query=query,
            limit=fetch_limit,
        )

    # --------------------------------------------------------
    # STEP 6: Select top-ranked candidates
    # --------------------------------------------------------

    top_results = candidates[:limit]

    if not top_results:

        return {
            "path": path,
            "query": query,
            "search_type": search_type,
            "total_chunks": total_chunks,
            "total_lines": None,
            "results": [],
            "message": "No matching chunks were found.",
        }

    # --------------------------------------------------------
    # STEP 7: Build results directly from indexed chunks
    # --------------------------------------------------------

    results = []

    for chunk, score, match_type in top_results:

        results.append({
            "chunk_index": chunk.chunk_index,
            "name": chunk.name,
            "start_line": chunk.start_line,
            "end_line": chunk.end_line,
            "content": chunk.content or "",
            "score": round(float(score), 4),
            "match_type": match_type,
        })

    # --------------------------------------------------------
    # STEP 8: Return final response
    # --------------------------------------------------------

    return {
        "path": path,
        "query": query,
        "search_type": search_type,
        "total_chunks": total_chunks,
        "total_lines": None,
        "results": results,
    }



async def get_index_status(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
) -> dict:
    """
    Get indexing status for a repository branch.

    Returns has_files, total_files, total_chunks, embedded_chunks,
    pending_chunks, status, and is_indexed.
    """

    # Check whether the selected branch has any synced files.
    has_files_query = (
        select(RepoFile.id)
        .where(
            RepoFile.repo_id == repo_id,
            RepoFile.branch == branch,
        )
        .exists()
    )

    # Total synced files for this branch.
    total_files_query = (
        select(func.count())
        .select_from(RepoFile)
        .where(
            RepoFile.repo_id == repo_id,
            RepoFile.branch == branch,
        )
        .scalar_subquery()
    )

    # Count all stored chunks for this branch whose SHA matches the current file version.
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

    # COUNT(column) excludes NULL values -> counts only chunks with embeddings.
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
    )

    statement = select(
        has_files_query.label("has_files"),
        total_files_query.label("total_files"),
        total_chunks_query.label("total_chunks"),
        embedded_chunks_query.label("embedded_chunks"),
    )

    result = await db.execute(statement)
    row = result.one()

    has_files = bool(row.has_files)
    total_files = row.total_files
    total_chunks = row.total_chunks
    embedded_chunks = row.embedded_chunks
    pending_chunks = total_chunks - embedded_chunks

    if not has_files:
        status = "no_files"
    elif total_chunks == 0:
        status = "files_without_chunks"
    elif embedded_chunks == 0:
        status = "chunks_without_embeddings"
    elif embedded_chunks < total_chunks:
        status = "partially_embedded"
    else:
        status = "embeddings_ready"

    return {
        "has_files": has_files,
        "total_files": total_files,
        "total_chunks": total_chunks,
        "embedded_chunks": embedded_chunks,
        "pending_chunks": pending_chunks,
        "status": status,
        "is_indexed": total_chunks > 0,
    }


async def find_references(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    symbol: str,
    path: str | None = None,
    limit: int = 30,
) -> list[dict]:
    """
    Find where a symbol is used across the repository (call sites, imports, references).
    Uses global hybrid search for the symbol; returns matches with line context.
    """
    symbol = symbol.strip()

    if not symbol:
        return [{"error": "Symbol cannot be empty"}]

    limit = max(1, min(limit, 100))

    # Global hybrid search for the symbol across the repository.
    results = await hybrid_search(
        db=db,
        repo_id=repo_id,
        branch=branch,
        query=symbol,
        limit=limit * 2,
    )

    references = []
    seen = set()

    for item in results:

        chunk = item["chunk"]

        # Restrict to a single file when path is provided.
        if path and chunk.path != path.strip():
            continue

        key = (
            chunk.repo_id,
            chunk.branch,
            chunk.path,
            chunk.chunk_index,
        )

        if key in seen:
            continue

        seen.add(key)

        is_definition = (
            chunk.name is not None and chunk.name.strip() == symbol
        )

        # Fetch full file content for a context snippet around the match.
        full_content = await _get_repo_blob_content(
            db,
            repo_id,
            branch,
            chunk.path,
        )

        if full_content is None:

            owner_name = await _get_repo_owner_name(db, repo_id)

            if owner_name:

                owner, repo = owner_name

                full_content = await _fetch_file_from_github(
                    owner,
                    repo,
                    branch,
                    chunk.path,
                )

        if full_content:

            lines = full_content.splitlines(keepends=True)

            start, end, context = _add_context_lines(
                lines,
                chunk.start_line,
                chunk.end_line,
                context_lines=5,
            )

            content = context

        else:

            start = chunk.start_line

            end = chunk.end_line

            content = chunk.content or ""

        references.append(
            {
                "path": chunk.path,
                "start_line": start,
                "end_line": end,
                "content": content,
                "score": round(float(item["score"]), 4),
                "is_definition": is_definition,
            }
        )

        if len(references) >= limit:
            break

    return references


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


