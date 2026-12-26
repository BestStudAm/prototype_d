"""Entrypoint for the standalone database-backed Worker."""

import argparse
import json
import logging
import signal
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Event, Thread
from types import FrameType
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import load_settings
from app.db.session import build_engine, build_session_factory
from app.modules.jobs.queue import Attempt, claim, complete, fail, heartbeat

logger = logging.getLogger(__name__)


class TransientJobError(Exception):
    """Explicit signal to retry; its message is not exposed."""

    def __init__(
        self, description: str = "", *, retry_after: int | None = None, public_message: str | None = None,
    ) -> None:
        super().__init__(description)
        self.retry_after = retry_after
        self.public_message = public_message


class LeaseLost(Exception):
    """This attempt was cancelled, expired or overtaken."""


class JobRejected(Exception):
    """Public, deliberately sanitized message created by a trusted handler."""


@dataclass(frozen=True)
class Publication:
    """Apply short domain writes in the same transaction as the queue result."""

    apply: Callable[[Session], dict[str, Any]]


class JobContext:
    def __init__(
        self, sessions: sessionmaker[Session], attempt: Attempt, lease_seconds: int
    ) -> None:
        self._sessions = sessions
        self.attempt = attempt
        self._lease_seconds = lease_seconds
        self.lost = Event()

    def read_session(self) -> Session:
        return self._sessions()

    def progress(self, percent: int) -> None:
        with self.checkpoint(percent):
            pass

    @contextmanager
    def checkpoint(self, percent: int = 0) -> Iterator[Session]:
        """Allow resumable cache writes only while the current attempt owns the job."""
        if self.lost.is_set():
            raise LeaseLost()
        with self._sessions.begin() as db:
            if not heartbeat(db, self.attempt, self._lease_seconds, percent):
                self.lost.set()
                raise LeaseLost()
            yield db

    def wait_for_provider(self, seconds: float) -> None:
        if self.lost.wait(seconds):
            raise LeaseLost()
        self.progress(0)


Handler = Callable[[JobContext, dict[str, Any]], dict[str, Any] | Publication]


def smoke_handler(context: JobContext, _payload: dict[str, Any]) -> dict[str, Any]:
    context.progress(50)
    return {"ok": True}


DEFAULT_HANDLERS: dict[str, Handler] = {"smoke": smoke_handler}


class Worker:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        handlers: Mapping[str, Handler],
        *,
        lease_seconds: int = 30,
        poll_seconds: float = 1,
    ) -> None:
        if lease_seconds < 3 or poll_seconds <= 0:
            raise ValueError("Invalid Worker timing")
        self.sessions = sessions
        self.handlers = handlers
        self.lease_seconds = lease_seconds
        self.poll_seconds = poll_seconds

    def _pulse(self, context: JobContext, stop: Event) -> None:
        while not stop.wait(self.lease_seconds / 3):
            try:
                context.progress(0)
            except LeaseLost:
                return
            except SQLAlchemyError:
                # Another pulse or a new worker may recover. Publication still checks the lease.
                logger.warning("Job heartbeat unavailable")

    def run_once(self) -> bool:
        with self.sessions.begin() as db:
            attempt = claim(db, self.lease_seconds)
        if attempt is None:
            return False

        handler = self.handlers.get(attempt.job_type)
        if handler is None:
            with self.sessions.begin() as db:
                fail(db, attempt, "Неизвестный тип задачи.", transient=False)
            return True

        context = JobContext(self.sessions, attempt, self.lease_seconds)
        stop_pulse = Event()
        pulse = Thread(target=self._pulse, args=(context, stop_pulse), daemon=True)
        pulse.start()
        try:
            try:
                outcome = handler(context, attempt.payload)
                with self.sessions.begin() as db:
                    if isinstance(outcome, Publication):
                        if not heartbeat(db, attempt, self.lease_seconds):
                            raise LeaseLost()
                        result = outcome.apply(db)
                    else:
                        result = outcome
                    if not isinstance(result, dict):
                        raise ValueError("Job result must be a JSON object")
                    json.dumps(result, allow_nan=False)
                    if not complete(db, attempt, result):
                        raise LeaseLost()
            except LeaseLost:
                return True
            except TransientJobError as error:
                with self.sessions.begin() as db:
                    fail(db, attempt, error.public_message or "Временная ошибка обработчика.", transient=True,
                         retry_after=error.retry_after)
            except JobRejected as error:
                with self.sessions.begin() as db:
                    fail(db, attempt, str(error)[:255], transient=False)
            except Exception:
                with self.sessions.begin() as db:
                    fail(db, attempt, "Обработчик не смог выполнить задачу.", transient=False)
        finally:
            stop_pulse.set()
            pulse.join()
        return True

    def run(self, stop: Event) -> None:
        while not stop.is_set():
            try:
                if self.run_once():
                    continue
            except SQLAlchemyError:
                logger.warning("Job queue unavailable")
            stop.wait(self.poll_seconds)


def main() -> None:
    from app.ai.providers import providers
    from app.ai.service import AIService
    from app.modules.analysis.service import analysis_handler
    from app.modules.documents.proposals import rewrite_handler
    from app.modules.generation.service import generation_handler
    from app.modules.git_import.service import import_handler
    from app.modules.indexing.service import index_handler

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Claim at most one job and exit")
    args = parser.parse_args()
    settings = load_settings()
    engine = build_engine(settings)
    sessions = build_session_factory(engine)
    ai = AIService(sessions, settings, *providers(settings))
    worker = Worker(
        sessions,
        {**DEFAULT_HANDLERS, "import_repository": import_handler(settings),
         "analyze_project": analysis_handler(), "index_project": index_handler(ai),
         "generate_document": generation_handler(ai), "rewrite_selection": rewrite_handler(ai),
         "regenerate_document": generation_handler(ai)},
        lease_seconds=settings.job_lease_seconds, poll_seconds=settings.job_poll_seconds,
    )
    stop = Event()

    def request_shutdown(_signal: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    logging.basicConfig(level=logging.INFO)
    try:
        if args.once:
            worker.run_once()
        else:
            worker.run(stop)
    finally:
        engine.dispose()


if __name__ == "__main__":
    # Handlers import the canonical module to share Publication and exception types.
    from app.worker import main as run_worker

    run_worker()
