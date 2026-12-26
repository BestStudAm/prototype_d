"""Typed configuration; its errors deliberately omit input values."""

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, StringConstraints, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Provider = Literal["fake", "gemini"]
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CODEATLAS_", hide_input_in_errors=True, env_ignore_empty=True
    )

    db_host: NonEmpty = "127.0.0.1"
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: NonEmpty = "codeatlas"
    db_user: NonEmpty = "codeatlas"
    db_password: SecretStr = SecretStr("codeatlas-local-only")
    storage_dir: Path = Path(__file__).resolve().parents[3] / "storage"
    environment: Literal["local", "production"] = "local"
    session_ttl_seconds: int = Field(default=28800, ge=60, le=604800)
    job_lease_seconds: int = Field(default=30, ge=3, le=600)
    job_poll_seconds: float = Field(default=1, ge=0.1, le=60)
    import_max_bytes: int = Field(default=100_000_000, ge=1, le=500_000_000)
    import_max_files: int = Field(default=1000, ge=1, le=10_000)
    import_max_file_bytes: int = Field(default=1_000_000, ge=1, le=5_000_000)
    import_timeout_seconds: int = Field(default=120, ge=1, le=600)

    llm_provider: Provider = "fake"
    embedding_provider: Provider = "fake"
    llm_model: NonEmpty = "gemini-3.1-flash-lite"
    embedding_model: NonEmpty = "gemini-embedding-2"
    embedding_dimensions: int = Field(default=768, ge=768, le=768)
    ai_timeout_seconds: int = Field(default=30, ge=1, le=120)
    ai_billing_mode: Literal["disabled", "free", "metered"] = "disabled"
    ai_daily_requests: int = Field(default=100, ge=1, le=10000)
    ai_gemini_requests_per_minute: int = Field(default=5, ge=1, le=60)
    ai_daily_tokens: int = Field(default=300_000, ge=1, le=100_000_000)
    ai_daily_cost_micros: int = Field(default=0, ge=0, le=100_000_000)
    ai_llm_input_price: int | None = Field(default=None, ge=0, le=100_000_000)
    ai_llm_output_price: int | None = Field(default=None, ge=0, le=100_000_000)
    ai_embedding_price: int | None = Field(default=None, ge=0, le=100_000_000)
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias="GEMINI_API_KEY")

    @model_validator(mode="after")
    def check_secrets(self) -> Self:
        if not self.db_password.get_secret_value().strip():
            raise ValueError("Database password is required")
        providers = (self.llm_provider, self.embedding_provider)
        if "gemini" in providers and (
            self.gemini_api_key is None or not self.gemini_api_key.get_secret_value().strip()
        ):
            raise ValueError("GEMINI_API_KEY is required when Gemini is selected")
        return self


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        issues = error.errors(include_url=False, include_context=False, include_input=False)
        if any(not issue["loc"] for issue in issues):
            raise RuntimeError(
                "Invalid CodeAtlas settings. Check the database password and the Gemini key "
                "if Gemini is selected."
            ) from None
        fields = ", ".join(sorted({str(issue["loc"][0]) for issue in issues}))
        raise RuntimeError(f"Invalid CodeAtlas settings. Check: {fields}.") from None
