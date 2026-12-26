import json

import httpx
import pytest
from pydantic import BaseModel

from app.ai.interfaces import ProviderFailure
from app.ai.providers import (
    FakeEmbedding,
    FakeLLM,
    GeminiAPI,
    GeminiEmbedding,
    GeminiLLM,
    providers,
)
from app.core.config import Settings


class Output(BaseModel):
    description: str


def test_fakes_are_network_free_and_deterministic() -> None:
    llm, provider = providers(Settings(llm_provider="fake", embedding_provider="fake"))
    assert isinstance(llm, FakeLLM) and isinstance(provider, FakeEmbedding)
    a = provider.embed_documents(["def calculate(): return 42", "other"])
    assert a.vectors == provider.embed_documents(["def calculate(): return 42", "other"]).vectors
    assert len(a.vectors[0]) == 768 and len(provider.calls) == 2
    with pytest.raises(ProviderFailure, match="invalid_schema"):
        llm.generate_structured("system", "prompt", 128, Output)


def test_gemini_structured_response_and_usage() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["contents"][0]["parts"][0]["text"] == "user context"
        assert body["generationConfig"]["responseMimeType"] == "application/json"
        assert request.headers["x-goog-api-key"] == "synthetic-token"
        return httpx.Response(200, json={
            "candidates": [{"finishReason": "STOP", "content": {
                "parts": [{"thought": True, "text": "hidden"}, {"text": '{"description":"valid"}'}],
            }}],
            "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 3, "thoughtsTokenCount": 2},
        }, headers={"x-request-id": "fake-request"})

    llm = GeminiLLM(GeminiAPI("synthetic-token", 5, transport=httpx.MockTransport(respond)),
                    "gemini-3.1-flash-lite")
    answer, usage = llm.generate_structured("system", "user context", 100, Output)
    assert answer.description == "valid" and usage.output_tokens == 5
    assert usage.request_id == "fake-request"


@pytest.mark.parametrize(("status", "code", "retry"), [
    (401, "provider_credentials", False), (429, "provider_rate_limit", True),
    (500, "provider_http_500", True), (200, "truncated_output", False),
])
def test_api_errors_are_typed_and_do_not_leak_body(
    status: int, code: str, retry: bool,
) -> None:
    api = GeminiAPI("token", 5, transport=httpx.MockTransport(lambda _: httpx.Response(
        status, json={"candidates": [{"finishReason": "MAX_TOKENS"}], "secret": "not for logs"},
        headers={"retry-after": "13"},
    )))
    with pytest.raises(ProviderFailure, match=code) as error:
        GeminiLLM(api, "gemini-3.1-flash-lite").generate("system", "question", 100)
    assert error.value.retryable == retry and "not for logs" not in str(error.value)
    if status == 429:
        assert error.value.retry_after == 13


@pytest.mark.parametrize("records", [
    [{"values": [1, 0, 0]}],
    [{"values": [1, 0, 0]}, {"values": [0, 0, 0]}],
    [{"values": [1, 0, 0]}, {"values": [1, 0]}],
    [{"values": [1, 0, 0]}, {"values": [1, 0, "NaN"]}],
])
def test_embedding_batch_rejects_bad_vectors(records: list[dict[str, list[int | str]]]) -> None:
    api = GeminiAPI("token", 5, transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"embeddings": records})
    ))
    with pytest.raises(ProviderFailure, match="invalid_embeddings"):
        GeminiEmbedding(api, "gemini-embedding-2", 3).embed_documents(["a", "b"])


def test_embedding_order_and_packing() -> None:
    sizes: list[int] = []

    def respond(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["requests"]
        sizes.append(len(inputs))
        assert all(len(record["content"]["parts"]) == 1 for record in inputs)
        return httpx.Response(200, json={"embeddings": [
            {"values": [int(r["content"]["parts"][0]["text"].rsplit(" ", 1)[-1]) + 1, 0, 0]}
            for r in inputs
        ]})

    api = GeminiAPI("token", 5, transport=httpx.MockTransport(respond))
    result = GeminiEmbedding(api, "gemini-embedding-2", 3).embed_documents(
        [f"example {i}" for i in range(13)]
    )
    assert sizes == [12, 1] and [v[0] for v in result.vectors] == list(range(1, 14))
