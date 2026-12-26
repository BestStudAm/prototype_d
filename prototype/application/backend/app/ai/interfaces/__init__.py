from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ValidationError


class ProviderFailure(Exception):
    def __init__(self, code: str, *, retryable: bool = False, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class Generation:
    text: str
    usage: Usage = Usage()


@dataclass(frozen=True)
class EmbeddingBatch:
    vectors: list[list[float]]
    usage: Usage = Usage()


@dataclass(frozen=True)
class EmbeddingProfile:
    provider: str
    model: str
    dimensions: int
    preprocessing: str


def estimate_tokens(text: str) -> int:
    """Conservative local budget proxy, not the provider's measured token count."""
    return len(text.encode("utf-8"))


def validate_generation[T: BaseModel](result: Generation, schema: type[T]) -> T:
    try:
        return schema.model_validate_json(result.text)
    except ValidationError:
        raise ProviderFailure("invalid_schema") from None


class LLMProvider(Protocol):
    provider: str
    model: str

    def generate(self, system: str, prompt: str, max_output: int) -> Generation: ...
    def generate_structured[T: BaseModel](
        self, system: str, prompt: str, max_output: int, schema: type[T]
    ) -> tuple[T, Usage]: ...
    def estimate_tokens(self, text: str) -> int: ...
    def health_check(self) -> bool: ...


class EmbeddingProvider(Protocol):
    profile: EmbeddingProfile

    def get_dimensions(self) -> int: ...
    def embed_query(self, query: str) -> EmbeddingBatch: ...
    def embed_documents(self, documents: list[str]) -> EmbeddingBatch: ...
    def document_input(self, document: str) -> str: ...
    def query_input(self, query: str) -> str: ...
