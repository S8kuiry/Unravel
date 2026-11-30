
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