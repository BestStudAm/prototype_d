"""Entrypoint for the CodeAtlas HTTP API."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from app.ai.providers import providers
from app.ai.service import AIService
from app.api.errors import install_error_handlers
from app.api.v1.router import router as api_router
from app.core.config import load_settings
from app.db.session import build_engine, build_session_factory


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    engine = build_engine(settings)
    application.state.settings = settings
    application.state.session_factory = build_session_factory(engine)
    try:
        application.state.ai = AIService(application.state.session_factory, settings, *providers(settings))
        yield
    finally:
        engine.dispose()


app = FastAPI(title="CodeAtlas API", version="0.1.0", lifespan=lifespan)
install_error_handlers(app)
app.include_router(api_router)


class HealthResponse(BaseModel):
    status: Literal["ok"]


@app.get("/health", tags=["health"])
def health() -> HealthResponse:
    """Report that the HTTP process is alive, without checking dependencies."""
    return HealthResponse(status="ok")
