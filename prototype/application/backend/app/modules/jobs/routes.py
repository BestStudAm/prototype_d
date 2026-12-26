from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.db.session import DbSession
from app.modules.auth.dependencies import ActiveSession, ProtectedSession
from app.modules.jobs.models import JobStatus
from app.modules.jobs.service import cancel_job, load_job, retry_job

router = APIRouter(prefix="/jobs", tags=["jobs"])


class JobPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    job_type: str
    status: JobStatus
    progress: int
    attempts: int
    max_attempts: int
    result: dict[str, Any] | None
    error: str | None = Field(validation_alias="error_message")
    next_run_at: datetime
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@router.get("/{job_id}", response_model=JobPublic)
def get_job(job_id: UUID, db: DbSession, auth: ActiveSession) -> JobPublic:
    return JobPublic.model_validate(load_job(db, auth.user.id, job_id))


@router.post("/{job_id}/cancel", response_model=JobPublic)
def cancel(job_id: UUID, db: DbSession, auth: ProtectedSession) -> JobPublic:
    response = JobPublic.model_validate(cancel_job(db, auth.user.id, job_id))
    db.commit()
    return response


@router.post("/{job_id}/retry", response_model=JobPublic)
def retry(job_id: UUID, db: DbSession, auth: ProtectedSession) -> JobPublic:
    response = JobPublic.model_validate(retry_job(db, auth.user.id, job_id))
    db.commit()
    return response
