import json
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.errors import APIError
from app.modules.jobs.models import Job, JobStatus
from app.modules.projects.service import load_owned_project


def _canonical_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, allow_nan=False, sort_keys=True, separators=(",", ":"))


def enqueue(
    db: Session,
    *,
    user_id: UUID,
    project_id: UUID,
    job_type: str,
    payload: dict[str, Any],
    idempotency_key: str,
    max_attempts: int = 3,
) -> Job:
    """Enqueue with the caller's transaction; do not make work visible before commit."""
    if not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError("Invalid idempotency key")
    if not job_type.strip() or len(job_type) > 64 or not 1 <= max_attempts <= 10:
        raise ValueError("Invalid job configuration")
    canonical = _canonical_payload(payload)
    load_owned_project(db, user_id, project_id)
    inserted = db.scalar(
        insert(Job)
        .values(
            user_id=user_id, project_id=project_id, job_type=job_type, payload=payload,
            idempotency_key=idempotency_key, max_attempts=max_attempts,
        )
        .on_conflict_do_nothing(constraint="uq_jobs_idempotency")
        .returning(Job)
    )
    if inserted is not None:
        return inserted

    existing = db.scalars(
        select(Job).where(
            Job.user_id == user_id, Job.project_id == project_id, Job.job_type == job_type,
            Job.idempotency_key == idempotency_key,
        )
    ).one()
    if canonical != _canonical_payload(existing.payload) or max_attempts != existing.max_attempts:
        raise APIError(409, "idempotency_conflict", "Этот ключ уже использован для другой задачи.")
    return existing


def load_job(db: Session, owner_id: UUID, job_id: UUID, *, lock: bool = False) -> Job:
    query = select(Job).where(Job.user_id == owner_id, Job.id == job_id)
    if lock:
        query = query.with_for_update()
    job = db.scalar(query)
    if job is None:
        raise APIError(404, "job_not_found", "Задача не найдена.")
    return job


def cancel_job(db: Session, owner_id: UUID, job_id: UUID) -> Job:
    job = load_job(db, owner_id, job_id, lock=True)
    if job.status == JobStatus.CANCELLED:
        return job
    if job.status not in (JobStatus.PENDING, JobStatus.RETRY_WAIT, JobStatus.RUNNING):
        raise APIError(409, "job_not_cancellable", "Задачу уже нельзя отменить.")
    job.status = JobStatus.CANCELLED
    job.lease_token = job.locked_until = None
    job.error_message = None
    job.finished_at = db.execute(select(func.clock_timestamp())).scalar_one()
    db.flush()
    return job


def retry_job(db: Session, owner_id: UUID, job_id: UUID) -> Job:
    job = load_job(db, owner_id, job_id, lock=True)
    if job.status != JobStatus.FAILED:
        raise APIError(409, "job_not_retryable", "Повторить можно только задачу с ошибкой.")
    job.status = JobStatus.PENDING
    job.attempts = job.progress = 0
    job.error_message = job.result = None
    job.started_at = job.finished_at = job.heartbeat_at = None
    job.next_run_at = db.execute(select(func.clock_timestamp())).scalar_one()
    db.flush()
    return job
