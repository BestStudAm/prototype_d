import hashlib
import json
import math
import re
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from pydantic import BaseModel

from app.ai.interfaces import (
    EmbeddingBatch,
    EmbeddingProfile,
    EmbeddingProvider,
    Generation,
    LLMProvider,
    ProviderFailure,
    Usage,
    estimate_tokens,
    validate_generation,
)
from app.core.config import Settings

BASE = "https://generativelanguage.googleapis.com/v1beta"
MODEL = re.compile(r"[a-z0-9][a-z0-9.-]{0,80}")


class LLMBase:
    provider: str
    model: str

    def generate(self, system: str, prompt: str, max_output: int) -> Generation:
        raise NotImplementedError

    def generate_structured[T: BaseModel](
        self, system: str, prompt: str, max_output: int, schema: type[T]
    ) -> tuple[T, Usage]:
        contract = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        result = self.generate(system + "\nReturn only JSON matching this schema: " + contract,
                               prompt, max_output)
        return validate_generation(result, schema), result.usage

    def estimate_tokens(self, text: str) -> int:
        return estimate_tokens(text)

    def health_check(self) -> bool:
        return True


class FakeLLM(LLMBase):
    provider = "fake"
    model = "fake-llm-v1"

    def __init__(self, respond: Callable[[str, str], str] | None = None) -> None:
        self.respond = respond or self._default
        self.calls: list[tuple[str, str, int]] = []

    @staticmethod
    def _default(_system: str, prompt: str) -> str:
        try:
            data = json.loads(prompt)
            if data.get("task") == "rewrite_selection":
                return json.dumps({"replacement": data["selected"] + " (Fake)"}, ensure_ascii=False)
            source = data["sources"][0]["id"]
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            return '{"sections":[]}'
        return json.dumps({"sections": [{
            "title": "Сведения из статического анализа",
            "body": "Демонстрационный результат Fake Provider; нейросеть не вызывалась.",
            "source_ids": [source], "symbol_ids": [],
        }]}, ensure_ascii=False)

    def generate(self, system: str, prompt: str, max_output: int) -> Generation:
        self.calls.append((system, prompt, max_output))
        value = self.respond(system, prompt)
        return Generation(value, Usage(estimate_tokens(system + prompt), estimate_tokens(value)))


class EmbeddingBase:
    profile: EmbeddingProfile

    def get_dimensions(self) -> int:
        return self.profile.dimensions

    def document_input(self, document: str) -> str:
        return f"title: none | text: {document}"

    def query_input(self, query: str) -> str:
        return f"task: code retrieval | query: {query}"

    def embed_query(self, query: str) -> EmbeddingBatch:
        return self._embed([self.query_input(query)])

    def embed_documents(self, documents: list[str]) -> EmbeddingBatch:
        vectors = []
        token_count = 0
        reported = True
        for i in range(0, len(documents), 12):
            batch = self._embed([self.document_input(doc) for doc in documents[i:i + 12]])
            vectors.extend(batch.vectors)
            reported &= batch.usage.input_tokens is not None
            token_count += batch.usage.input_tokens or 0
        return EmbeddingBatch(vectors, Usage(token_count if reported else None))

    def _embed(self, inputs: list[str]) -> EmbeddingBatch:
        raise NotImplementedError


class FakeEmbedding(EmbeddingBase):
    def __init__(self, dimensions: int = 768) -> None:
        self.profile = EmbeddingProfile("fake", "fake-hash-v1", dimensions, "gemini-code-v1")
        self.calls: list[list[str]] = []

    def _embed(self, inputs: list[str]) -> EmbeddingBatch:
        self.calls.append(inputs)
        vectors = []
        for text in inputs:
            values = [0.0] * self.get_dimensions()
            body = text.rsplit(" | query: ", 1)[-1].removeprefix("title: none | text: ")
            terms = re.findall(r"\w+", body.casefold())
            for term in terms or ["empty"]:
                idx = int.from_bytes(hashlib.blake2b(term.encode(), digest_size=4).digest(), "big")
                values[idx % len(values)] += 1
            norm = math.sqrt(sum(x * x for x in values))
            vectors.append([value / norm for value in values])
        return EmbeddingBatch(vectors, Usage(sum(map(estimate_tokens, inputs))))


def _retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        if value.isascii() and value.isdigit() and len(value) <= 9:
            return int(value)
        target = parsedate_to_datetime(value)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        return max(0, math.ceil((target - datetime.now(UTC)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


class GeminiAPI:
    def __init__(self, key: str, timeout: int, *, transport: httpx.BaseTransport | None = None) -> None:
        self.client = httpx.Client(
            base_url=BASE + "/", headers={"x-goog-api-key": key},
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5)), transport=transport,
            follow_redirects=False, trust_env=False,
        )

    def request(self, model: str, endpoint: str = "", payload: dict[str, Any] | None = None
                ) -> tuple[dict[str, Any], str | None]:
        if not MODEL.fullmatch(model):
            raise ProviderFailure("invalid_model")
        try:
            response = self.client.request(
                "POST" if endpoint else "GET",
                f"models/{model}{':' + endpoint if endpoint else ''}", json=payload,
            )
        except (httpx.TimeoutException, httpx.TransportError):
            raise ProviderFailure("provider_connection", retryable=True) from None
        if not response.is_success:
            status = response.status_code
            code = "provider_credentials" if status in {401, 403} else (
                "provider_rate_limit" if status == 429 else f"provider_http_{status}"
            )
            after = _retry_after(response.headers.get("retry-after"))
            raise ProviderFailure(code, retryable=status == 429 or status >= 500, retry_after=after)
        try:
            body = response.json()
        except ValueError:
            raise ProviderFailure("invalid_provider_response") from None
        if not isinstance(body, dict):
            raise ProviderFailure("invalid_provider_response")
        request_id = response.headers.get("x-request-id")
        return body, request_id[:128] if request_id else None


def _usage(body: dict[str, Any], request_id: str | None) -> Usage:
    row = body.get("usageMetadata")
    if not isinstance(row, dict):
        return Usage(request_id=request_id)
    prompt, output, thoughts = (
        row.get("promptTokenCount"), row.get("candidatesTokenCount"), row.get("thoughtsTokenCount")
    )
    return Usage(
        prompt if type(prompt) is int and prompt >= 0 else None,
        (output + (thoughts if type(thoughts) is int and thoughts >= 0 else 0))
        if type(output) is int and output >= 0 else None, request_id,
    )


class GeminiLLM(LLMBase):
    provider = "gemini"

    def __init__(self, api: GeminiAPI, model: str) -> None:
        self.api = api
        self.model = model

    def _generate(self, system: str, prompt: str, max_output: int, json_mode: bool) -> Generation:
        settings: dict[str, Any] = {"maxOutputTokens": max_output, "temperature": 0}
        if json_mode:
            settings["responseMimeType"] = "application/json"
        body, request_id = self.api.request(self.model, "generateContent", {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": settings,
        })
        try:
            candidate = body["candidates"][0]
            finish = candidate["finishReason"]
            if finish != "STOP":
                raise ProviderFailure("truncated_output" if finish == "MAX_TOKENS" else "invalid_finish")
            text = "".join(p.get("text", "") for p in candidate["content"]["parts"]
                           if not p.get("thought")).strip()
        except (IndexError, KeyError, TypeError, AttributeError):
            raise ProviderFailure("invalid_provider_response") from None
        if not text:
            raise ProviderFailure("empty_output")
        return Generation(text, _usage(body, request_id))

    def generate(self, system: str, prompt: str, max_output: int) -> Generation:
        return self._generate(system, prompt, max_output, False)

    def generate_structured[T: BaseModel](
        self, system: str, prompt: str, max_output: int, schema: type[T]
    ) -> tuple[T, Usage]:
        contract = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        result = self._generate(system + "\nReturn this JSON schema: " + contract, prompt, max_output, True)
        return validate_generation(result, schema), result.usage

    def health_check(self) -> bool:
        try:
            self.api.request(self.model)
            return True
        except ProviderFailure:
            return False


class GeminiEmbedding(EmbeddingBase):
    def __init__(self, api: GeminiAPI, model: str, dimensions: int) -> None:
        self.api = api
        self.profile = EmbeddingProfile("gemini", model, dimensions, "gemini-code-v1")

    def _embed(self, inputs: list[str]) -> EmbeddingBatch:
        body, request_id = self.api.request(self.profile.model, "batchEmbedContents", {
            "requests": [
                {"model": f"models/{self.profile.model}", "content": {"parts": [{"text": value}]},
                 "outputDimensionality": self.get_dimensions()} for value in inputs
            ],
        })
        try:
            vectors = [record["values"] for record in body["embeddings"]]
            valid = len(vectors) == len(inputs) and all(
                len(row) == self.get_dimensions()
                and all(type(value) in {int, float} and math.isfinite(value) for value in row)
                and any(row) for row in vectors
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            valid = False
            vectors = []
        if not valid:
            raise ProviderFailure("invalid_embeddings")
        return EmbeddingBatch(vectors, _usage(body, request_id))


def providers(settings: Settings) -> tuple[LLMProvider, EmbeddingProvider]:
    if settings.llm_provider == settings.embedding_provider == "fake":
        return FakeLLM(), FakeEmbedding(settings.embedding_dimensions)
    if settings.gemini_api_key is None or settings.ai_billing_mode == "disabled":
        raise ProviderFailure("cloud_not_enabled")
    api = GeminiAPI(settings.gemini_api_key.get_secret_value(), settings.ai_timeout_seconds)
    llm: LLMProvider = GeminiLLM(api, settings.llm_model) if settings.llm_provider == "gemini" else FakeLLM()
    embedding: EmbeddingProvider = (
        GeminiEmbedding(api, settings.embedding_model, settings.embedding_dimensions)
        if settings.embedding_provider == "gemini" else FakeEmbedding(settings.embedding_dimensions)
    )
    return llm, embedding
