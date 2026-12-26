from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, func, select, update

from app.ai.interfaces import ProviderFailure, Usage
from app.ai.models import AIRequest
from app.ai.providers import FakeEmbedding, FakeLLM
from app.ai.service import AIService
from app.core.config import Settings
from app.db.session import build_session_factory


def test_parallel_reservation_and_sanitized_usage(api_app: FastAPI, postgres_engine: Engine) -> None:
    service = AIService(
        build_session_factory(postgres_engine),
        Settings(ai_billing_mode="free", ai_daily_requests=1), FakeLLM(), FakeEmbedding(),
    )
    gate = Barrier(2, timeout=5)

    def attempt() -> str:
        gate.wait()
        try:
            return service._run("gemini", "fixture", "generate", 10, 10, None,
                                lambda: ("private snippet", Usage(9, 2, "provider-id")))
        except ProviderFailure as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = pool.submit(attempt), pool.submit(attempt)
        assert {one.result(timeout=10), two.result(timeout=10)} == {"budget_exhausted", "private snippet"}
    with service.sessions() as db:
        row = db.scalars(select(AIRequest)).one()
        assert row.status == "completed" and row.input_tokens == 9
        assert row.provider_request_id == "provider-id" and row.estimated_cost_micros == 0
    metered = AIService(service.sessions, Settings(ai_billing_mode="metered"), FakeLLM(), FakeEmbedding())
    with pytest.raises(ProviderFailure, match="price_not_configured"):
        metered._cost("gemini", "generate", 10, 10)


def test_gemini_pacing_shared_by_worker_and_api(api_app: FastAPI, postgres_engine: Engine) -> None:
    settings = Settings(ai_billing_mode="free")
    sessions = build_session_factory(postgres_engine)
    worker = AIService(sessions, settings, FakeLLM(), FakeEmbedding())
    api = AIService(sessions, settings, FakeLLM(), FakeEmbedding())
    attempts: list[str] = []

    def hit_cloud() -> tuple[str, Usage]:
        attempts.append("called")
        return "ok", Usage()

    def rate_limited() -> tuple[str, Usage]:
        raise ProviderFailure("provider_rate_limit", retryable=True)

    with pytest.raises(ProviderFailure, match="provider_rate_limit"):
        worker._run("gemini", "embedding", "embed_document", 1, 0, None, rate_limited)
    with pytest.raises(ProviderFailure, match="gemini_pacing") as blocked:
        api._run("gemini", "llm", "generate", 1, 0, None, hit_cloud)
    assert blocked.value.retry_after is not None and 50 < blocked.value.retry_after <= 65
    assert attempts == []

    def fast_forward(seconds: float) -> None:
        assert 50 < seconds <= 65
        with sessions.begin() as db:
            db.execute(update(AIRequest).values(created_at=func.clock_timestamp() - timedelta(seconds=70)))

    assert worker._run("gemini", "embedding", "embed_document", 1, 0, None,
                       hit_cloud, wait=fast_forward) == "ok"
    with pytest.raises(ProviderFailure, match="gemini_pacing") as spaced:
        api._run("gemini", "llm", "generate", 1, 0, None, hit_cloud)
    assert spaced.value.retry_after is not None and 8 <= spaced.value.retry_after <= 13
    assert attempts == ["called"]
    with sessions() as db:
        assert len(list(db.scalars(select(AIRequest.id)))) == 2  # Local waits never consume cloud quota.
