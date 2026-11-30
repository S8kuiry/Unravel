from  uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from services.search.hybrid_search import hybrid_search
from crud.github import GITHUB_API_URL, make_client  # adjust import path if needed
from models.github import RepoFile, Repository
from .tool_helper import _build_structure_response


async def search_repository(
        db:AsyncSession,
        repo_id:UUID,
        branch:str,
        query:str,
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
        try:
            async with make_client() as client:
                response = await client.get(
                    f"{GITHUB_API_URL}/repos/{owner}/{repo}/git/trees/{branch}",
                    params={"recursive": "1"},
                )

            if response.status_code == 200:
                data = response.json()
                github_paths = sorted(
                    item["path"]
                    for item in data.get("tree", [])
                    if item.get("type") == "blob"
                )
                return _build_structure_response(
                    all_paths=github_paths,
                    branch=branch,
                    prefix=prefix,
                )
        except Exception:
            pass

    return {
        "error": (
            "The repository hasn't been indexed yet. Please wait until "
            "indexing is complete and try again, as I am unable to get "
            "information right now."
        )
    }