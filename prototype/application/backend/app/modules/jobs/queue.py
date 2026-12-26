from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, and_, case, func, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import Job
from app.modules.jobs.models import JobStatus

clock = func.clock_timestamp(type_=DateTime(timezone=True))
ready_statuses = (JobStatus.PENDING, JobStatus.RETRY_WAIT)


@dataclass(frozen=True)
class Attempt:
    job_id: UUID
    job_type: str
    payload: dict[str, Any]
    token: UUID
    number: int
    max_attempts: int


def claim(db: Session, lease_seconds: int) -> Attempt | None:
    """Reserve ready work in a short caller-owned transaction."""
    job = db.scalar(
        select(Job)
        .where(or_(
            and_(Job.status.in_(ready_statuses), Job.next_run_at <= clock),
            and_(Job.status == JobStatus.RUNNING, Job.locked_until <= clock),
        ))
        .order_by(
            case((Job.status == JobStatus.RUNNING, Job.locked_until), else_=Job.next_run_at),
            Job.created_at, Job.id,
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return None

    now = db.execute(select(clock)).scalar_one()
    if job.attempts >= job.max_attempts:
        job.status = JobStatus.FAILED
        job.error_message = "Исчерпан лимит попыток после истечения аренды."
        job.finished_at = now
        job.lease_token = job.locked_until = None
        return None

    token = uuid4()
    job.status = JobStatus.RUNNING
    job.lease_token = token
    job.locked_until = now + timedelta(seconds=lease_seconds)
    job.heartbeat_at = now
    job.started_at = job.started_at or now
    job.finished_at = None
    job.attempts += 1
    job.progress = 0
    job.error_message = None
    return Attempt(job.id, job.job_type, job.payload, token, job.attempts, job.max_attempts)


def _owned(attempt: Attempt) -> ColumnElement[bool]:
    return and_(
        Job.id == attempt.job_id, Job.status == JobStatus.RUNNING,
        Job.lease_token == attempt.token,
    )


def _write_attempt(db: Session, attempt: Attempt, **values: Any) -> bool:
    owned = _owned(attempt)
    if db.scalar(select(Job.id).where(owned).with_for_update()) is None:
        return False
    # Check time after taking the lock, not before a possible wait for a competing write.
    return db.scalar(
        update(Job)
        .where(owned, Job.locked_until > clock)
        .values(**values)
        .returning(Job.id)
    ) is not None


def heartbeat(db: Session, attempt: Attempt, lease_seconds: int, progress: int = 0) -> bool:
    if not 0 <= progress <= 99:
        raise ValueError("Running progress must be between 0 and 99")
    return _write_attempt(
        db, attempt, heartbeat_at=clock, locked_until=clock + timedelta(seconds=lease_seconds),
        progress=func.greatest(Job.progress, progress),
    )


def complete(db: Session, attempt: Attempt, result: dict[str, Any]) -> bool:
    """Publish only with the current lease; commit with any related domain writes."""
    return _write_attempt(
        db, attempt, status=JobStatus.COMPLETED, result=result, progress=100, error_message=None,
        finished_at=clock, lease_token=None, locked_until=None,
    )


def backoff_seconds(number: int) -> int:
    if number < 1:
        raise ValueError("Attempt number starts at one")
    return min(60, 1 << min(number - 1, 6))


def fail(
    db: Session, attempt: Attempt, message: str, *, transient: bool, retry_after: int | None = None
) -> bool:
    should_retry = transient and attempt.number < attempt.max_attempts
    values: dict[str, Any] = {
        "status": JobStatus.RETRY_WAIT if should_retry else JobStatus.FAILED,
        "error_message": message,
        "finished_at": None if should_retry else clock,
        "lease_token": None,
        "locked_until": None,
    }
    if should_retry:
        values["next_run_at"] = clock + timedelta(
            seconds=max(backoff_seconds(attempt.number), retry_after or 0)
        )
    return _write_attempt(db, attempt, **values)
