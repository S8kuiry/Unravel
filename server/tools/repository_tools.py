from uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.github import RepoFile, Repository
from services.search.hybrid_search import hybrid_search
from .tool_helper import (
    _build_structure_response,
    _fetch_github_tree_paths,
)

NOT_INDEXED_ERROR = (
    "The repository hasn't been indexed yet. Please wait until "
    "indexing is complete and try again, as I am unable to get "
    "information right now."
)

# Cap path-search results to keep broad substring matches (e.g. ".py") from flooding context
MAX_PATH_SEARCH_RESULTS = 50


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