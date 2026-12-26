import asyncio
import os

import pytest

from app.core.config import load_settings
from app.main import app


@pytest.fixture(autouse=True)
def isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.upper().startswith("CODEATLAS_") or name.upper() == "GEMINI_API_KEY":
            monkeypatch.delenv(name)


def test_starts_in_fake_mode_without_key() -> None:
    async def start() -> None:
        async with app.router.lifespan_context(app):
            settings = app.state.settings
            assert settings.llm_provider == settings.embedding_provider == "fake"
            assert settings.embedding_dimensions == 768
            assert settings.gemini_api_key is None

    asyncio.run(start())


def test_invalid_port_fails_startup_without_printing_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEATLAS_DB_PORT", "do-not-log-this-value")

    async def start() -> None:
        async with app.router.lifespan_context(app):
            pytest.fail("Startup unexpectedly succeeded")

    with pytest.raises(RuntimeError, match="db_port") as error:
        asyncio.run(start())
    assert "do-not-log-this-value" not in str(error.value)


def test_gemini_requires_explicit_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEATLAS_EMBEDDING_PROVIDER", "gemini")
    with pytest.raises(RuntimeError, match="Gemini key"):
        load_settings()


def test_key_is_masked_in_settings_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEATLAS_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-key-for-this-test")
    settings = load_settings()
    assert settings.llm_provider == "gemini"
    assert "synthetic-key-for-this-test" not in repr(settings)
