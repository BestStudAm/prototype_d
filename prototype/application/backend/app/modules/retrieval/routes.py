from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.ai.interfaces import ProviderFailure
from app.ai.service import AIService
from app.api.errors import APIError
from app.db.session import DbSession
from app.modules.analysis.models import CodeSymbol
from app.modules.analysis.routes import project_snapshot
from app.modules.git_import.models import ProjectSnapshot
from app.modules.projects.dependencies import OwnedProject
from app.modules.projects.models import Project
from app.modules.retrieval.search import Hit, build_context, retrieve

router = APIRouter(prefix="/projects", tags=["retrieval"])


def get_ai(request: Request) -> AIService:
    return cast(AIService, request.app.state.ai)


AI = Annotated[AIService, Depends(get_ai)]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
    snapshot_id: UUID | None = None
    target_id: UUID | None = None
    top_k: int = Field(default=5, ge=1, le=20)


def require_ready(db: DbSession, project: Project, explicit: UUID | None) -> ProjectSnapshot:
    snapshot_id = explicit if explicit is not None else project.active_snapshot_id
    if snapshot_id is None:
        raise APIError(409, "index_not_ready", "Нет готового индекса проекта.")
    snapshot = project_snapshot(db, project.id, snapshot_id)
    if snapshot.status != "ready":
        raise APIError(409, "index_not_ready", "Индекс снимка не готов.")
    return snapshot


@router.post("/{project_id}/search")
def search(body: SearchRequest, db: DbSession, ai: AI, project: OwnedProject) -> list[Hit]:
    snapshot = require_ready(db, project, body.snapshot_id)
    if body.target_id is not None:
        target = db.get(CodeSymbol, body.target_id)
        if target is None or target.snapshot_id != snapshot.id:
            raise APIError(404, "symbol_not_found", "Сущность не найдена в данном снимке.")
    db.commit()  # No request transaction is held during the embedding API call.
    try:
        return build_context(retrieve(db, ai, snapshot, body.query, body.top_k, body.target_id), 5000)
    except ProviderFailure as error:
        if error.code == "gemini_pacing":
            raise APIError(
                429, error.code, f"Достигнут лимит Gemini. Повторите через {error.retry_after} сек.",
            ) from None
        raise APIError(503, error.code, "AI-поиск временно недоступен.") from None
    except ValueError:
        raise APIError(409, "index_incompatible", "Индекс несовместим или цель не помещается в бюджет.") from None
