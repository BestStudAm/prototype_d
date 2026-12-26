from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.api.errors import APIError
from app.db.session import DbSession
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.git_import.validator import ImportRejected, validate_repository
from app.modules.jobs.service import enqueue
from app.modules.projects.dependencies import OwnedProject, WritableProject

router = APIRouter(prefix="/projects", tags=["git"])


class JobAccepted(BaseModel):
    job_id: UUID
    status: str


class FileEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    relative_path: str
    language: str
    size_bytes: int
    line_count: int
    parse_status: str


class SnapshotTree(BaseModel):
    snapshot_id: UUID
    commit_sha: str
    branch: str
    status: str
    skipped: dict[str, int]
    files: list[FileEntry]


@router.post("/{project_id}/import", status_code=202)
def request_import(
    db: DbSession, project: WritableProject,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> JobAccepted:
    try:
        repository = validate_repository(project.repository_url, project.default_branch)
        job = enqueue(
            db, user_id=project.owner_id, project_id=project.id, job_type="import_repository",
            payload={"project_id": str(project.id), "url": repository.url, "branch": repository.branch},
            idempotency_key=key,
        )
    except ValueError as exc:
        raise APIError(
            422, "invalid_import", str(exc) if isinstance(exc, ImportRejected) else "Недопустимый ключ."
        ) from None
    db.commit()
    return JobAccepted(job_id=job.id, status=job.status)


@router.get("/{project_id}/tree")
def read_tree(db: DbSession, project: OwnedProject, snapshot_id: UUID | None = None) -> SnapshotTree:
    query = select(ProjectSnapshot).where(ProjectSnapshot.project_id == project.id)
    if snapshot_id is not None:
        query = query.where(ProjectSnapshot.id == snapshot_id)
    snapshot = db.scalar(query.order_by(ProjectSnapshot.created_at.desc(), ProjectSnapshot.id).limit(1))
    if snapshot is None:
        raise APIError(404, "snapshot_not_found", "Снимок не найден.")
    files = db.scalars(select(SourceFile).where(SourceFile.snapshot_id == snapshot.id)
                       .order_by(SourceFile.relative_path))
    return SnapshotTree(
        snapshot_id=snapshot.id, commit_sha=snapshot.commit_sha, branch=snapshot.branch,
        status=snapshot.status, skipped=snapshot.skipped,
        files=[FileEntry.model_validate(f) for f in files],
    )
