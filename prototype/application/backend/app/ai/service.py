import json
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from math import ceil
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.interfaces import (
    EmbeddingBatch,
    EmbeddingProvider,
    LLMProvider,
    ProviderFailure,
    Usage,
    estimate_tokens,
)
from app.ai.models import AIRequest
from app.core.config import Settings

ProviderWait = Callable[[float], None]
RATE_LIMIT_COOLDOWN = 60


def pacing_delay(now: datetime, latest: datetime, rpm: int, cooldown: datetime | None) -> int:
    # Spread requests evenly, with a small margin around the rolling-minute boundary.
    earliest = latest + timedelta(seconds=60 / rpm + 0.1)
    return max(0, ceil((max(earliest, cooldown or earliest) - now).total_seconds()))


class AIService:
    def __init__(
        self, sessions: sessionmaker[Session], settings: Settings, llm: LLMProvider,
        embedding: EmbeddingProvider,
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self.llm = llm
        self.embedding = embedding

    def _cost(self, provider: str, operation: str, tokens_in: int, tokens_out: int) -> int:
        if provider == "fake" or self.settings.ai_billing_mode == "free":
            return 0
        if self.settings.ai_billing_mode == "disabled":
            raise ProviderFailure("cloud_not_enabled")
        input_rate = (
            self.settings.ai_llm_input_price if operation == "generate"
            else self.settings.ai_embedding_price
        )
        output_rate = self.settings.ai_llm_output_price if operation == "generate" else 0
        if input_rate is None or output_rate is None:
            raise ProviderFailure("price_not_configured")
        return ceil((tokens_in * input_rate + tokens_out * output_rate) / 1_000_000)

    def _reserve(
        self, provider: str, model: str, operation: str, tokens_in: int, tokens_out: int,
        job_id: UUID | None,
    ) -> UUID:
        tokens = tokens_in + tokens_out
        cost = self._cost(provider, operation, tokens_in, tokens_out)
        with self.sessions.begin() as db:
            # One quota allocator per application DB; no transaction is held during the API call.
            db.execute(select(func.pg_advisory_xact_lock(1856342111)))
            utc_day = func.date_trunc("day", func.timezone("UTC", func.now()))
            count, used_tokens, used_cost = db.execute(select(
                func.count(), func.coalesce(func.sum(AIRequest.estimated_tokens), 0),
                func.coalesce(func.sum(AIRequest.estimated_cost_micros), 0),
            ).where(
                AIRequest.provider == provider,
                func.timezone("UTC", AIRequest.created_at) >= utc_day,
            )).one()
            if provider != "fake" and (
                count + 1 > self.settings.ai_daily_requests
                or used_tokens + tokens > self.settings.ai_daily_tokens
                or used_cost + cost > self.settings.ai_daily_cost_micros
            ):
                raise ProviderFailure("budget_exhausted")
            now = db.execute(select(func.clock_timestamp())).scalar_one()
            if provider == "gemini":
                latest = db.scalar(select(AIRequest.created_at).where(AIRequest.provider == provider)
                                   .order_by(AIRequest.created_at.desc()).limit(1))
                if latest is not None:
                    recent_limit = db.execute(select(AIRequest.created_at, AIRequest.latency_ms).where(
                        AIRequest.provider == provider, AIRequest.error_code == "provider_rate_limit",
                        AIRequest.created_at >= now - timedelta(seconds=RATE_LIMIT_COOLDOWN + 120),
                    ).order_by(AIRequest.created_at.desc()).limit(1)).one_or_none()
                    cooldown = (
                        recent_limit.created_at + timedelta(
                            seconds=RATE_LIMIT_COOLDOWN, milliseconds=recent_limit.latency_ms or 0
                        ) if recent_limit else None
                    )
                    delay = pacing_delay(now, latest, self.settings.ai_gemini_requests_per_minute, cooldown)
                    if delay:
                        raise ProviderFailure("gemini_pacing", retryable=True, retry_after=delay)
            request = AIRequest(
                job_id=job_id, provider=provider, model=model, operation=operation,
                status="reserved", estimated_tokens=tokens, estimated_cost_micros=cost,
                created_at=now,
            )
            db.add(request)
            db.flush()
            return request.id

    def _run[T](
        self, provider: str, model: str, operation: str, tokens_in: int, tokens_out: int,
        job_id: UUID | None, invoke: Callable[[], tuple[T, Usage]], *, wait: ProviderWait | None = None,
    ) -> T:
        while True:
            try:
                request_id = self._reserve(provider, model, operation, tokens_in, tokens_out, job_id)
                break
            except ProviderFailure as error:
                if error.code != "gemini_pacing" or wait is None or error.retry_after is None:
                    raise
                wait(error.retry_after)
        started = time.monotonic()
        usage = Usage()
        error_code = None
        try:
            value, usage = invoke()
            return value
        except ProviderFailure as error:
            error_code = error.code
            raise
        except Exception:
            error_code = "internal_provider_error"
            raise
        finally:
            with self.sessions.begin() as db:
                row = db.get(AIRequest, request_id)
                if row is not None:
                    row.status = "failed" if error_code else "completed"
                    row.error_code = error_code
                    row.provider_request_id = usage.request_id
                    row.input_tokens = usage.input_tokens
                    row.output_tokens = usage.output_tokens
                    row.latency_ms = round((time.monotonic() - started) * 1000)

    def generate[T: BaseModel](
        self, system: str, prompt: str, max_output: int, schema: type[T], job_id: UUID,
        *, wait: ProviderWait | None = None,
    ) -> T:
        reserve = estimate_tokens(system + prompt) + estimate_tokens(
            json.dumps(schema.model_json_schema(), ensure_ascii=False)
        ) + 64
        return self._run(
            self.llm.provider, self.llm.model, "generate", reserve, max_output, job_id,
            lambda: self.llm.generate_structured(system, prompt, max_output, schema), wait=wait,
        )

    @staticmethod
    def _embeddings(batch: EmbeddingBatch) -> tuple[list[list[float]], Usage]:
        return batch.vectors, batch.usage

    def embed_documents(
        self, docs: list[str], job_id: UUID, *, wait: ProviderWait | None = None,
    ) -> list[list[float]]:
        if not 1 <= len(docs) <= 12:
            raise ValueError("An accounted request must contain 1–12 documents")
        return self._run(
            self.embedding.profile.provider, self.embedding.profile.model, "embed_document",
            sum(estimate_tokens(self.embedding.document_input(doc)) for doc in docs), 0, job_id,
            lambda: self._embeddings(self.embedding.embed_documents(docs)), wait=wait,
        )

    def embed_query(
        self, query: str, job_id: UUID | None = None, *, wait: ProviderWait | None = None,
    ) -> list[float]:
        return self._run(
            self.embedding.profile.provider, self.embedding.profile.model, "embed_query",
            estimate_tokens(self.embedding.query_input(query)), 0, job_id,
            lambda: self._embeddings(self.embedding.embed_query(query)), wait=wait,
        )[0]
