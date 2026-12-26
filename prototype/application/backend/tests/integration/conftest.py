import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import Engine

from app.core.config import Settings
from app.db.session import build_engine
from app.main import app


@pytest.fixture(scope="session")
def postgres_settings() -> Settings:
    name = os.getenv("CODEATLAS_TEST_DB_NAME")
    if name is None:
        pytest.skip("Run application/tools/check.py --stack for PostgreSQL verification")
    if not re.fullmatch(r"codeatlas_test_[a-f0-9]{12}", name):
        pytest.fail("Integration tests require a disposable CodeAtlas test database")
    return Settings(
        db_host="127.0.0.1",
        db_port=int(os.environ["CODEATLAS_TEST_DB_PORT"]),
        db_name=name,
        db_user="codeatlas_integration",
        db_password=SecretStr("local-integration-only"),
        llm_provider="fake",
        embedding_provider="fake",
    )


@pytest.fixture
def postgres_engine(postgres_settings: Settings) -> Iterator[Engine]:
    engine = build_engine(postgres_settings)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def migration_config(postgres_settings: Settings) -> Config:
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.attributes["settings"] = postgres_settings
    return config


@pytest.fixture
def api_app(
    migration_config: Config, postgres_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FastAPI]:
    for key in list(os.environ):
        if key.upper().startswith("CODEATLAS_") and not key.upper().startswith("CODEATLAS_TEST_"):
            monkeypatch.delenv(key)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("CODEATLAS_DB_HOST", postgres_settings.db_host)
    monkeypatch.setenv("CODEATLAS_DB_PORT", str(postgres_settings.db_port))
    monkeypatch.setenv("CODEATLAS_DB_NAME", postgres_settings.db_name)
    monkeypatch.setenv("CODEATLAS_DB_USER", postgres_settings.db_user)
    monkeypatch.setenv("CODEATLAS_DB_PASSWORD", postgres_settings.db_password.get_secret_value())
    command.upgrade(migration_config, "head")
    try:
        yield app
    finally:
        command.downgrade(migration_config, "base")
