from sqlalchemy import select
from crud.github import GITHUB_API_URL, make_client  # adjust import path if needed
from models.github import RepoFile, Repository
from sqlalchemy.ext.asyncio import AsyncSession
from  uuid import UUID




# structures the  respponse of the folder structrue

LARGE_REPO_WARNING_THRESHOLD = 2000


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