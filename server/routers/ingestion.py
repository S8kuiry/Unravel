from fastapi import APIRouter, Depends, HTTPException, status, Request, Query
from sqlalchemy.ext.asyncio import AsyncSession
from ingestion.chunker import chunk_file_content
from db.database import get_db
from security.auth import get_current_uid
import uuid
from pydantic import BaseModel

from uuid import UUID
from fastapi.responses import StreamingResponse
from sqlalchemy import select, and_
from models.github import Repository, RepoFile, RepoBlob, RepoIndexJob
from services.repository_progress import repository_index_progress_stream
from services.indexing_service import enqueue_fetched_files_for_indexing
from inngest_worker.inngest_client import send_indexing_event


router = APIRouter(
    prefix="/ingestion",
    tags=["Ingestion"],
)

# 1. Define the expected request body schema using Pydantic
class FileChunkRequest(BaseModel):
    path: str
    content: str
    max_lines: int = 80
    max_chars: int = 12000

@router.post('/chunks')
async def chunker(payload: FileChunkRequest):
    try:
        # 2. Pass the fields directly from the validated payload into your function
        chunks = chunk_file_content(
            path=payload.path,
            content=payload.content,
            max_lines=payload.max_lines,
            max_chars=payload.max_chars,
        )
        return {"success": True, "total_chunks": len(chunks), "chunks": chunks}

    except ValueError as e:
        # Use 400 Bad Request for invalid parameters instead of 401 (Unauthorized)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        # Fallback for unexpected errors
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred: {str(e)}",
        )


# sse endpoint



@router.get("/repositories/{repo_id}/index-status")
async def repository_index_status(
    repo_id: UUID,
    branch: str = Query(default="main"),
    uid: str = Depends(get_current_uid),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Repository.id).where(
            Repository.id == repo_id,
            Repository.user_uid == uid,
        )
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found",
        )

    file_rows = await db.execute(
        select(RepoFile.path, RepoFile.sha).where(
            RepoFile.repo_id == repo_id,
            RepoFile.branch == branch,
        )
    )
    files = {p: s for p, s in file_rows.all()}

    binary_rows = await db.execute(
        select(RepoBlob.path).where(
            RepoBlob.repo_id == repo_id,
            RepoBlob.is_binary.is_(True),
        )
    )
    binary_paths = {p for (p,) in binary_rows.all()}

    job_rows = await db.execute(
        select(RepoIndexJob.path, RepoIndexJob.blob_sha, RepoIndexJob.status).where(
            RepoIndexJob.repo_id == repo_id,
            RepoIndexJob.branch == branch,
        )
    )

    has_active_jobs = False
    has_any_jobs = False
    completed_shas: dict[str, set[str]] = {}
    active_shas: dict[str, set[str]] = {}

    for path, blob_sha, job_status in job_rows.all():
        has_any_jobs = True
        if job_status in ("pending", "processing"):
            has_active_jobs = True
            active_shas.setdefault(path, set()).add(blob_sha)
        elif job_status == "completed":
            completed_shas.setdefault(path, set()).add(blob_sha)

    non_binary_files = {p: s for p, s in files.items() if p not in binary_paths}
    changed_files: list[str] = []
    indexed_count = 0

    for path, sha in non_binary_files.items():
        if sha in completed_shas.get(path, ()):
            indexed_count += 1
        elif sha in active_shas.get(path, ()):
            pass
        elif has_any_jobs:
            changed_files.append(path)

    if has_active_jobs:
        index_status = "indexing"
    elif not has_any_jobs:
        index_status = "idle"
    elif changed_files:
        index_status = "stale"
    else:
        index_status = "indexed"

    return {
        "status": index_status,
        "changed_files": sorted(changed_files),
        "total_files": len(non_binary_files),
        "indexed_files": indexed_count,
    }


@router.post("/repositories/{repo_id}/index")
async def start_repository_indexing(
    repo_id: UUID,
    branch: str = Query(default="main"),
    uid: str = Depends(get_current_uid),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Repository.id).where(
            Repository.id == repo_id,
            Repository.user_uid == uid,
        )
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found",
        )

    indexing_result = await enqueue_fetched_files_for_indexing(
        db=db,
        repo_id=repo_id,
        branch=branch,
    )
    await db.commit()

    created = indexing_result.get("created", 0)
    if created > 0:
        await send_indexing_event(repo_id=repo_id, branch=branch)

    return {"status": "started", "created": created}


@router.get("/repositories/{repo_id}/index-progress")
async def repository_index_progress(
    repo_id: UUID,
    request: Request,
    branch: str = Query(default="main"),
    uid: str = Depends(get_current_uid),
    db: AsyncSession = Depends(get_db),
):

    # Verify repository ownership.
    result = await db.execute(
        select(Repository.id).where(
            Repository.id == repo_id,
            Repository.user_uid == uid,
        )
    )

    if result.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found",
        )

    # Delegate SSE generation to the service.
    return StreamingResponse(
        repository_index_progress_stream(
            repo_id=repo_id,
            branch=branch,
            request=request,
            db=db,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )