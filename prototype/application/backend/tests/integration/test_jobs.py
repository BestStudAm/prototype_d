import asyncio
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import APIError
from app.db.models import Job, Project, User
from app.db.session import build_session_factory
from app.modules.jobs.models import JobStatus
from app.modules.jobs.queue import Attempt, claim, clock, complete, heartbeat
from app.modules.jobs.service import enqueue
from app.worker import DEFAULT_HANDLERS, JobContext, TransientJobError, Worker

QueueFixture = tuple[sessionmaker[Session], UUID, UUID]


@pytest.fixture
def queue(postgres_engine: Engine, api_app: FastAPI) -> QueueFixture:
    factory = build_session_factory(postgres_engine)
    with factory.begin() as db:
        user = User(email="owner@example.com", display_name="Owner", password_hash="fixture")
        db.add(user)
        db.flush()
        project = Project(owner_id=user.id, name="Queue", repository_url="https://github.com/x/y")
        db.add(project)
        db.flush()
    return factory, user.id, project.id


def add_job(queue: QueueFixture, key: str = "example", **kwargs: Any) -> UUID:
    factory, user, project = queue
    with factory.begin() as db:
        args: dict[str, Any] = {
            "user_id": user, "project_id": project, "job_type": "smoke",
            "payload": {}, "idempotency_key": key, **kwargs,
        }
        return enqueue(db, **args).id


@pytest.mark.parametrize(
    ("field", "value"), [("progress", -1), ("progress", 101), ("status", "running"), ("attempts", 4)]
)
def test_job_constraints(
    queue: tuple[sessionmaker[Session], UUID, UUID], field: str, value: Any
) -> None:
    factory, user, project = queue
    with pytest.raises(IntegrityError), factory.begin() as db:
        db.add(Job(user_id=user, project_id=project, job_type="smoke", payload={},
                   idempotency_key="invalid", **{field: value}))


def test_different_project_owner_is_rejected_by_fk(
    queue: tuple[sessionmaker[Session], UUID, UUID]
) -> None:
    factory, _, project = queue
    with pytest.raises(IntegrityError), factory.begin() as db:
        other = User(email="other@example.com", display_name="Other", password_hash="fixture")
        db.add(other)
        db.flush()
        db.add(Job(user_id=other.id, project_id=project, job_type="smoke",
                   payload={}, idempotency_key="foreign"))


def test_idempotency_is_scoped_and_conflicts_do_not_duplicate(
    queue: tuple[sessionmaker[Session], UUID, UUID]
) -> None:
    first = add_job(queue, payload={"b": True, "a": 1})
    assert add_job(queue, payload={"a": 1, "b": True}) == first
    with pytest.raises(APIError) as error:
        add_job(queue, payload={"a": True, "b": True})
    assert error.value.status_code == 409
    assert add_job(queue, job_type="different") != first
    factory, user, project = queue
    with pytest.raises(IntegrityError), factory.begin() as db:
        db.add(Job(user_id=user, project_id=project, job_type="smoke",
                   payload={}, idempotency_key="example"))


def test_concurrent_enqueue_returns_one_id(queue: QueueFixture) -> None:
    gate = Barrier(2, timeout=5)

    def submit() -> UUID:
        gate.wait()
        return add_job(queue, payload={"input": "same"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(submit), pool.submit(submit)
        assert first.result(timeout=10) == second.result(timeout=10)
    with queue[0]() as db:
        assert db.scalar(select(func.count()).select_from(Job)) == 1


def get_job(queue: QueueFixture, job_id: UUID) -> Job:
    with queue[0]() as db:
        result = db.get(Job, job_id)
        assert result is not None
        return result


def test_skip_locked_and_live_lease_prevent_a_second_claim(queue: QueueFixture) -> None:
    job_id = add_job(queue)
    factory = queue[0]
    with factory.begin() as first:
        attempt = claim(first, 30)
        assert attempt and attempt.job_id == job_id
        with factory.begin() as second:
            assert claim(second, 30) is None
    with factory.begin() as second:
        assert claim(second, 30) is None
    assert get_job(queue, job_id).attempts == 1


def test_heartbeat_progress_and_completion(queue: QueueFixture) -> None:
    job_id = add_job(queue)
    factory = queue[0]
    with factory.begin() as db:
        attempt = claim(db, 3)
        assert attempt
    before = get_job(queue, job_id)
    with factory.begin() as db:
        assert heartbeat(db, attempt, 30, 60)
        assert heartbeat(db, attempt, 30, 20)
        with pytest.raises(ValueError):
            heartbeat(db, attempt, 30, 100)
    updated = get_job(queue, job_id)
    assert updated.progress == 60 and updated.heartbeat_at is not None
    assert before.locked_until and updated.locked_until and updated.locked_until > before.locked_until
    with factory.begin() as db:
        assert complete(db, attempt, {"value": 7})
        assert not complete(db, attempt, {"value": 8})
    final = get_job(queue, job_id)
    assert final.progress == 100 and final.result == {"value": 7}
    assert final.finished_at and final.lease_token is None


def test_worker_dispatches_and_stores_only_safe_failures(queue: QueueFixture) -> None:
    def crash(_context: JobContext, _payload: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("secret not safe to serialize")

    worker = Worker(queue[0], {**DEFAULT_HANDLERS, "crash": crash})
    stopped = Event()
    stopped.set()
    success = add_job(queue, key="success")
    worker.run(stopped)
    assert get_job(queue, success).status == JobStatus.PENDING
    unknown = add_job(queue, key="unknown", job_type="unknown")
    broken = add_job(queue, key="broken", job_type="crash")
    for _ in range(3):
        assert worker.run_once()
    assert not worker.run_once()
    assert get_job(queue, success).result == {"ok": True}
    assert get_job(queue, unknown).status == JobStatus.FAILED
    failed = get_job(queue, broken)
    assert failed.status == JobStatus.FAILED and failed.attempts == 1
    assert failed.error_message and "secret" not in failed.error_message


def test_retry_schedule_and_budget_without_sleep(queue: QueueFixture) -> None:
    def temporarily_unavailable(_context: JobContext, _payload: dict[str, Any]) -> dict[str, Any]:
        raise TransientJobError("private upstream details")

    job_id = add_job(queue, job_type="transient", max_attempts=3)
    worker = Worker(queue[0], {"transient": temporarily_unavailable})
    for number in (1, 2):
        assert worker.run_once()
        retry = get_job(queue, job_id)
        assert retry.status == JobStatus.RETRY_WAIT and retry.attempts == number
        assert retry.error_message and "private" not in retry.error_message
        with queue[0].begin() as db:
            assert retry.heartbeat_at is not None
            assert retry.next_run_at >= retry.heartbeat_at + timedelta(seconds=2 ** (number - 1))
            # Move the clock boundary via DB data rather than waiting.
            retry_time = db.execute(select(clock)).scalar_one() + timedelta(hours=1)
            db.execute(update(Job).where(Job.id == job_id).values(next_run_at=retry_time))
        assert not worker.run_once()
        with queue[0].begin() as db:
            db.execute(update(Job).where(Job.id == job_id).values(
                next_run_at=clock - timedelta(seconds=1)
            ))
    assert worker.run_once()
    assert not worker.run_once()
    final = get_job(queue, job_id)
    assert final.status == JobStatus.FAILED and final.attempts == 3


def test_expired_last_attempt_is_failed(queue: QueueFixture) -> None:
    job_id = add_job(queue, max_attempts=1)
    with queue[0].begin() as db:
        attempt = claim(db, 30)
        assert attempt
        db.execute(update(Job).where(Job.id == job_id).values(
            locked_until=clock - timedelta(seconds=1)
        ))
        assert not complete(db, attempt, {"stale": True})
    assert not Worker(queue[0], DEFAULT_HANDLERS).run_once()
    failed = get_job(queue, job_id)
    assert failed.status == JobStatus.FAILED and failed.result is None


def test_worker_process_kill_recovers_and_fences_old_result(queue: QueueFixture) -> None:
    job_id = add_job(queue)
    script = """
from threading import Event
from app.core.config import load_settings
from app.db.session import build_engine, build_session_factory
from app.worker import Worker

def hold(ctx, payload):
    ctx.progress(25)
    Event().wait(35)
    return {"stale": True}

engine = build_engine(load_settings())
Worker(build_session_factory(engine), {"smoke": hold}, lease_seconds=3).run_once()
"""
    proc = subprocess.Popen([sys.executable, "-c", script])
    try:
        deadline = time.monotonic() + 10
        while True:
            row = get_job(queue, job_id)
            if row.status == JobStatus.RUNNING and row.progress == 25:
                break
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        assert row.lease_token is not None
        old = Attempt(job_id, row.job_type, row.payload, row.lease_token, 1, row.max_attempts)
        # A second OS process may run while the first holds the lease; it must do no work.
        subprocess.run([sys.executable, "-m", "app.worker", "--once"], check=True, timeout=10)
        assert get_job(queue, job_id).attempts == 1
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)

    deadline = time.monotonic() + 10
    while True:
        with queue[0]() as db:
            if db.scalar(select(Job.id).where(Job.id == job_id, Job.locked_until <= clock)):
                break
        assert time.monotonic() < deadline
        time.sleep(0.05)
    with queue[0].begin() as db:
        assert not heartbeat(db, old, 30, 80)
    subprocess.run([sys.executable, "-m", "app.worker", "--once"], check=True, timeout=10)
    with queue[0].begin() as db:
        assert not complete(db, old, {"stale": True})
    final = get_job(queue, job_id)
    assert final.status == JobStatus.COMPLETED and final.attempts == 2
    assert final.result == {"ok": True}


def test_worker_renews_a_live_attempt_without_progress_calls(queue: QueueFixture) -> None:
    job_id = add_job(queue)
    entered, finish = Event(), Event()

    def wait_for_finish(_ctx: JobContext, _payload: dict[str, Any]) -> dict[str, Any]:
        entered.set()
        if not finish.wait(10):
            raise RuntimeError("Test did not release its attempt")
        return {"ok": True}

    worker = Worker(queue[0], {"smoke": wait_for_finish}, lease_seconds=3)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(worker.run_once)
        try:
            assert entered.wait(5)
            initial = get_job(queue, job_id)
            deadline = time.monotonic() + 5
            while True:
                row = get_job(queue, job_id)
                if row.heartbeat_at != initial.heartbeat_at:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.05)
            assert initial.locked_until and row.locked_until and row.locked_until > initial.locked_until
        finally:
            finish.set()
        assert running.result(timeout=5)
    assert get_job(queue, job_id).status == JobStatus.COMPLETED


def test_job_api_scopes_status_cancellation_and_retry(
    api_app: FastAPI, postgres_engine: Engine
) -> None:
    factory = build_session_factory(postgres_engine)
    root = "/api/v1"

    def crash(_ctx: JobContext, _payload: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("internal information")

    async def account(client: AsyncClient, email: str) -> tuple[UUID, dict[str, str]]:
        body = {"email": email, "password": "local-smoke-password"}
        registered = await client.post(f"{root}/auth/register", json={**body, "display_name": "Test"})
        assert registered.status_code == 201
        logged_in = await client.post(f"{root}/auth/login", json=body)
        assert logged_in.status_code == 200
        return UUID(logged_in.json()["id"]), {"X-CSRF-Token": logged_in.headers["X-CSRF-Token"]}

    async def scenario() -> None:
        transport = ASGITransport(app=api_app)
        async with (
            api_app.router.lifespan_context(api_app),
            AsyncClient(transport=transport, base_url="http://test") as owner,
            AsyncClient(transport=transport, base_url="http://test") as other,
        ):
            user, csrf = await account(owner, "api-owner@example.com")
            with factory.begin() as db:
                project = Project(owner_id=user, name="Jobs", repository_url="https://github.com/x/y")
                db.add(project)
                db.flush()
            scope = (factory, user, project.id)
            job_id = add_job(scope, payload={"private": "do not expose"})
            path = f"{root}/jobs/{job_id}"
            assert (await other.get(path)).status_code == 401
            _, other_csrf = await account(other, "api-other@example.com")
            assert (await other.get(path)).status_code == 404
            assert (await other.get(f"{root}/jobs/{uuid4()}")).status_code == 404
            for operation in ("cancel", "retry"):
                assert (await other.post(f"{path}/{operation}", headers=other_csrf)).status_code == 404
                assert (await owner.post(f"{path}/{operation}")).status_code == 403
            view = await owner.get(path)
            assert view.status_code == 200 and view.json()["status"] == "pending"
            assert not {"payload", "idempotency_key", "lease_token"} & view.json().keys()
            assert (await owner.post(f"{path}/retry", headers=csrf)).status_code == 409

            with factory.begin() as db:
                attempt = claim(db, 30)
                assert attempt
            cancelled = await owner.post(f"{path}/cancel", headers=csrf)
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            assert (await owner.post(f"{path}/cancel", headers=csrf)).status_code == 200
            with factory.begin() as db:
                assert not complete(db, attempt, {"late": True})

            second = add_job(scope, "restart")
            second_path = f"{root}/jobs/{second}"
            assert Worker(factory, {"smoke": crash}).run_once()
            failed = (await owner.get(second_path)).json()
            assert failed["status"] == "failed" and failed["error"]
            restarted = await owner.post(f"{second_path}/retry", headers=csrf)
            assert restarted.status_code == 200
            assert restarted.json()["id"] == str(second) and restarted.json()["attempts"] == 0
            assert restarted.json()["status"] == "pending" and restarted.json()["error"] is None
            assert Worker(factory, DEFAULT_HANDLERS).run_once()
            completed = (await owner.get(second_path)).json()
            assert completed["status"] == "completed" and completed["result"] == {"ok": True}
            assert (await owner.post(f"{second_path}/cancel", headers=csrf)).status_code == 409

    asyncio.run(scenario())
