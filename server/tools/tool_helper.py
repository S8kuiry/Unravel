from sqlalchemy import select, func, or_
from crud.github import GITHUB_API_URL, make_client
from models.github import RepoFile, Repository, RepoBlob, RepoChunk
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID
from  services.embedding_service import embed_search_query
import re
import asyncio


LARGE_REPO_WARNING_THRESHOLD = 2000
# ============================================================
# Search Configuration
# ============================================================

MIN_SEMANTIC_SIMILARITY = 0.30



# structures the  respponse of the folder structrue


def _build_structure_response(
    all_paths: list[str],
    branch: str,
    prefix: str,
) -> dict:
    total_repo_files = len(all_paths)
    files = (
        [p for p in all_paths if p.startswith(f"{prefix}/")]
        if prefix
        else all_paths
    )

    response = {
        "branch": branch,
        "path": prefix or "/",
        "total_repo_files": total_repo_files,
        "files": files,
    }

    if total_repo_files >= LARGE_REPO_WARNING_THRESHOLD:
        response["warning"] = (
            f"Large repository ({total_repo_files} total files). "
            "Prefer passing a specific `path` prefix when inspecting a "
            "particular directory."
        )

    return response


async def _fetch_github_tree_paths(
    owner: str,
    repo: str,
    branch: str,
) -> list[str] | None:
    try:
        async with make_client() as client:
            response = await client.get(
                f"{GITHUB_API_URL}/repos/{owner}/{repo}/git/trees/{branch}",
                params={"recursive": "1"},
            )
        if response.status_code == 200:
            data = response.json()
            return sorted(
                item["path"]
                for item in data.get("tree", [])
                if item.get("type") == "blob"
            )
    except Exception:
        pass

    return None


async def _get_repo_owner_name(db: AsyncSession, repo_id: UUID) -> tuple[str, str] | None:
    """Get owner and repo name from Repository table."""
    result = await db.execute(
        select(Repository.owner, Repository.name).where(Repository.id == repo_id)
    )
    row = result.one_or_none()
    if row:
        return row.owner, row.name
    return None


async def _get_repo_blob_content(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str,
) -> str | None:
    """Get file content from RepoBlob cache, verifying SHA matches RepoFile."""
    # Get the expected SHA from RepoFile for this branch
    file_result = await db.execute(
        select(RepoFile.sha).where(
            RepoFile.repo_id == repo_id,
            RepoFile.branch == branch,
            RepoFile.path == path,
        )
    )
    expected_sha = file_result.scalar_one_or_none()
    if not expected_sha:
        return None

    # Get cached blob content
    blob_result = await db.execute(
        select(RepoBlob.content, RepoBlob.sha, RepoBlob.is_binary).where(
            RepoBlob.repo_id == repo_id,
            RepoBlob.path == path,
        )
    )
    blob_row = blob_result.one_or_none()
    if not blob_row:
        return None

    content, blob_sha, is_binary = blob_row
    if is_binary or content is None:
        return None

    # Verify SHA matches (content is current for this branch)
    if blob_sha != expected_sha:
        return None

    return content


async def _fetch_file_from_github(
    owner: str,
    repo: str,
    branch: str,
    path: str,
) -> str | None:
    """Fetch raw file content from GitHub API."""
    try:
        async with make_client() as client:
            from urllib.parse import quote
            response = await client.get(
                f"{GITHUB_API_URL}/repos/{owner}/{repo}/contents/{quote(path)}",
                headers={"Accept": "application/vnd.github.raw+json"},
                params={"ref": branch},
            )
        if response.status_code == 200:
            return response.text
    except Exception:
        pass
    return None


def _add_context_lines(
    lines: list[str],
    start_line: int,
    end_line: int,
    context_lines: int,
) -> tuple[int, int, str]:
    """Add context lines around a chunk, return adjusted start/end and content."""
    total = len(lines)
    adj_start = max(1, start_line - context_lines)
    adj_end = min(total, end_line + context_lines)
    content = "".join(lines[adj_start - 1:adj_end])
    return adj_start, adj_end, content



# ============================================================
# Query Identification Helpers
# ============================================================

def _clean_search_query(query: str) -> str:
    """Clean basic formatting from the search query."""

    query = query.strip().strip("`'\"").strip()

    # Convert function calls like get_repository_structure()
    # into identifier queries.
    query = re.sub(r"\s*\(\s*\)\s*$", "", query)

    return query.strip()


def _extract_symbol_name(query: str) -> str:
    """
    Extract the final identifier from a qualified symbol.

    Example:
        Repository.get_repository_structure
        -> get_repository_structure
    """

    query = _clean_search_query(query)

    parts = re.split(r"::|->|\.", query)

    return parts[-1].strip()


def _normalize_symbol_name(name: str) -> str:
    """
    Normalize identifier naming styles.

    get_repository_structure -> getrepositorystructure
    getRepositoryStructure   -> getrepositorystructure
    """

    return re.sub(r"[^a-z0-9]", "", name.lower())


def _identify_search_type(query: str) -> str:
    """
    Identify whether the query requires keyword or semantic search.

    Returns:
        keyword
        semantic
    """

    query = _clean_search_query(query)

    if not query:
        return "keyword"

    identifier = r"[A-Za-z_$][A-Za-z0-9_$]*"

    qualified_identifier = (
        rf"{identifier}(?:(?:\.|::|->){identifier})*"
    )

    # Single identifiers and qualified symbols use keyword search.
    if re.fullmatch(qualified_identifier, query):
        return "keyword"

    # Natural-language phrases and questions use semantic search.
    return "semantic"


async def _keyword_search_chunks(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str,
    query: str,
    limit: int,
) -> list[tuple]:
    """
    Keyword retrieval for a specific repository file.

    Matching strategies:
        1. Exact symbol-name matching
        2. Normalized symbol-name matching
        3. Exact identifier occurrence in code
        4. Trigram similarity
        5. PostgreSQL full-text search

    Returns:
        [(chunk, score, match_type), ...]
    """

    cleaned_query = _clean_search_query(query)
    symbol = _extract_symbol_name(cleaned_query)

    if not symbol:
        return []

    base_filters = [
        RepoChunk.repo_id == repo_id,
        RepoChunk.branch == branch,
        RepoChunk.path == path,
        RepoChunk.blob_sha
        == select(RepoFile.sha)
        .where(
            RepoFile.repo_id == RepoChunk.repo_id,
            RepoFile.branch == RepoChunk.branch,
            RepoFile.path == RepoChunk.path,
        )
        .scalar_subquery(),
    ]

    candidates = {}

    # --------------------------------------------------------
    # Helper: add candidate without duplication
    # --------------------------------------------------------

    def add_candidate(chunk, score: float, match_type: str):

        key = (
            chunk.repo_id,
            chunk.branch,
            chunk.path,
            chunk.chunk_index,
        )

        if key not in candidates:
            candidates[key] = {
                "chunk": chunk,
                "score": score,
                "match_types": set(),
            }

        candidate = candidates[key]

        candidate["score"] = max(
            candidate["score"],
            score,
        )

        candidate["match_types"].add(match_type)

    # --------------------------------------------------------
    # 1. Exact and normalized symbol-name matching
    # --------------------------------------------------------

    normalized_query = _normalize_symbol_name(symbol)

    normalized_name = func.regexp_replace(
        func.lower(RepoChunk.name),
        r"[^a-z0-9]",
        "",
        "g",
    )

    exact_stmt = (
        select(RepoChunk)
        .where(
            *base_filters,
            RepoChunk.name.is_not(None),
            or_(
                func.lower(RepoChunk.name).in_({
                    cleaned_query.lower(),
                    symbol.lower(),
                }),
                normalized_name == normalized_query,
            ),
        )
        .limit(limit)
    )

    exact_result = await db.execute(exact_stmt)

    for chunk in exact_result.scalars().all():

        add_candidate(
            chunk,
            score=100.0,
            match_type="exact_symbol_name",
        )

    # --------------------------------------------------------
    # 2. Exact identifier occurrence in code content
    # --------------------------------------------------------

    identifier_pattern = (
        rf"(^|[^A-Za-z0-9_])"
        rf"{re.escape(symbol)}"
        rf"($|[^A-Za-z0-9_])"
    )

    content_stmt = (
        select(RepoChunk)
        .where(
            *base_filters,
            RepoChunk.content.is_not(None),
            RepoChunk.content.op("~*")(identifier_pattern),
        )
        .limit(limit)
    )

    content_result = await db.execute(content_stmt)

    for chunk in content_result.scalars().all():

        add_candidate(
            chunk,
            score=80.0,
            match_type="identifier_content",
        )

    # --------------------------------------------------------
    # 3. Trigram similarity on chunk names
    # --------------------------------------------------------

    similarity = func.similarity(
        RepoChunk.name,
        symbol,
    ).label("similarity")

    trigram_stmt = (
        select(RepoChunk, similarity)
        .where(
            *base_filters,
            RepoChunk.name.is_not(None),
            RepoChunk.name.op("%")(symbol),
        )
        .order_by(similarity.desc())
        .limit(limit)
    )

    trigram_result = await db.execute(trigram_stmt)

    for chunk, similarity_score in trigram_result.all():

        similarity_score = float(similarity_score)

        add_candidate(
            chunk,
            score=50.0 + similarity_score,
            match_type="trigram_symbol_name",
        )

    # --------------------------------------------------------
    # 4. PostgreSQL full-text search
    # --------------------------------------------------------

    search_query = func.websearch_to_tsquery(
        "english",
        symbol,
    )

    rank = func.ts_rank(
        RepoChunk.search_vector,
        search_query,
    ).label("rank")

    full_text_stmt = (
        select(RepoChunk, rank)
        .where(
            *base_filters,
            RepoChunk.search_vector.is_not(None),
            RepoChunk.search_vector.op("@@")(search_query),
        )
        .order_by(rank.desc())
        .limit(limit)
    )

    full_text_result = await db.execute(full_text_stmt)

    for chunk, rank_score in full_text_result.all():

        rank_score = float(rank_score)

        add_candidate(
            chunk,
            score=10.0 + min(rank_score, 1.0),
            match_type="full_text",
        )

    # --------------------------------------------------------
    # 5. Deduplicate and rank
    # --------------------------------------------------------

    ranked = sorted(
        candidates.values(),
        key=lambda item: item["score"],
        reverse=True,
    )

    return [
        (
            item["chunk"],
            item["score"],
            "|".join(sorted(item["match_types"])),
        )
        for item in ranked[:limit]
    ]



async def _semantic_search_chunks(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str,
    query: str,
    limit: int,
    min_similarity: float = MIN_SEMANTIC_SIMILARITY,
) -> list[tuple]:
    """
    Semantic retrieval using vector cosine similarity.

    Returns:
        [(chunk, similarity, "semantic"), ...]
    """

    # 1. Generate query embedding.
    query_embedding = await embed_search_query(query)

    # 2. Calculate cosine distance.
    distance_expr = RepoChunk.embedding.cosine_distance(
        query_embedding
    )

    # 3. Retrieve relevant chunks.
    stmt = (
        select(
            RepoChunk,
            distance_expr.label("distance"),
        )
        .where(
            RepoChunk.repo_id == repo_id,
            RepoChunk.branch == branch,
            RepoChunk.path == path,
            RepoChunk.embedding.is_not(None),
            distance_expr <= (1.0 - min_similarity),
        )
        .order_by(distance_expr.asc())
        .limit(limit)
    )

    result = await db.execute(stmt)

    # 4. Convert distance to similarity.
    candidates = []

    for chunk, distance_value in result.all():

        similarity = 1.0 - float(distance_value)

        candidates.append(
            (
                chunk,
                similarity,
                "semantic",
            )
        )

    return candidates


async def _fallback_search_file_content(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str,
    query: str,
    search_type: str,
    limit: int,
    context_lines: int,
) -> dict:
    """
    Fallback when a file has no indexed chunks.

    Keyword search:
        Searches literal identifiers in fetched source.

    Semantic search:
        Requires indexed embeddings.
    """

    owner_name = await _get_repo_owner_name(db, repo_id)

    if not owner_name:
        return {"error": "Repository not found"}

    owner, repo = owner_name

    content = await _fetch_file_from_github(
        owner,
        repo,
        branch,
        path,
    )

    if content is None:
        return {"error": f"File not found: {path}"}

    lines = content.splitlines(keepends=True)

    # Semantic retrieval cannot work without indexed embeddings.
    if search_type == "semantic":

        return {
            "path": path,
            "query": query,
            "search_type": "semantic",
            "error": (
                "Semantic search is unavailable because this file "
                "has no indexed chunks or embeddings. "
                "Index the file and try again."
            ),
        }

    # Keyword fallback.
    symbol = _extract_symbol_name(query)

    pattern = re.compile(
        rf"(?<![A-Za-z0-9_]){re.escape(symbol)}(?![A-Za-z0-9_])",
        re.IGNORECASE,
    )

    matches = []

    for line_index, line in enumerate(lines):

        if not pattern.search(line):
            continue

        start, end, context = _add_context_lines(
            lines,
            line_index + 1,
            line_index + 1,
            context_lines,
        )

        matches.append({
            "chunk_index": len(matches),
            "name": None,
            "start_line": start,
            "end_line": end,
            "content": context,
            "score": 1.0,
            "match_type": "keyword_fallback",
        })

        if len(matches) >= limit:
            break

    return {
        "path": path,
        "query": query,
        "search_type": "keyword",
        "total_chunks": 0,
        "total_lines": len(lines),
        "results": matches,
        "fallback": True,
    }
# ============================================================
# File Read Helpers
# ============================================================

MAX_READ_LINES = 2000
DEFAULT_READ_LIMIT = 500


async def _get_file_content(
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    path: str,
) -> tuple[str, int] | tuple[None, None]:
    """
    Get full file content with line count.
    Tries RepoBlob cache first, falls back to GitHub API.
    Returns (content, total_lines) or (None, None) if not found.
    """
    # Try cache first
    content = await _get_repo_blob_content(db, repo_id, branch, path)
    if content is not None:
        return content, len(content.splitlines())

    # Fallback to GitHub
    owner_name = await _get_repo_owner_name(db, repo_id)
    if not owner_name:
        return None, None

    owner, repo = owner_name
    content = await _fetch_file_from_github(owner, repo, branch, path)
    if content is not None:
        return content, len(content.splitlines())

    return None, None


def _slice_file_content(
    content: str,
    offset_lines: int = 0,
    limit_lines: int = DEFAULT_READ_LIMIT,
    start_line: int | None = None,
    end_line: int | None = None,
) -> tuple[int, int, str, bool]:
    """
    Slice file content by either offset/limit OR exact start/end lines.
    Returns (actual_start_line, actual_end_line, sliced_content, truncated).
    Lines are 1-based inclusive.
    """
    lines = content.splitlines(keepends=True)
    total_lines = len(lines)

    if start_line is not None and end_line is not None:
        # Exact range mode (read_file_range)
        start = max(1, start_line)
        end = min(total_lines, end_line)
        if start > end:
            start, end = 1, 0  # empty
    else:
        # Paginated mode (read_file)
        start = max(1, offset_lines + 1)
        end = min(total_lines, start + limit_lines - 1)

    if start > total_lines:
        return total_lines + 1, total_lines, "", True

    sliced = "".join(lines[start - 1:end])
    truncated = end < total_lines
    return start, end, sliced, truncated


def _build_read_response(
    path: str,
    start_line: int,
    end_line: int,
    total_lines: int,
    content: str,
    truncated: bool,
) -> dict:
    """Build standardized read response."""
    return {
        "path": path,
        "content": content,
        "start_line": start_line,
        "end_line": end_line,
        "total_lines": total_lines,
        "truncated": truncated,
    }