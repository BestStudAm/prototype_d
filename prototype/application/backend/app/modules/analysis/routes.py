from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.errors import APIError
from app.db.session import DbSession
from app.modules.analysis.models import CodeRelation, CodeSymbol, UnresolvedReference
from app.modules.auth.dependencies import ActiveSession
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.knowledge_graph.query import walk
from app.modules.projects.dependencies import OwnedProject
from app.modules.projects.models import Project

router = APIRouter(tags=["code"])


class SymbolView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    snapshot_id: UUID
    file_id: UUID
    parent_id: UUID | None
    name: str
    qualified_name: str
    kind: str
    signature: str
    docstring: str | None
    start_line: int
    end_line: int
    detail: dict[str, Any]


class SymbolPage(BaseModel):
    items: list[SymbolView]
    total: int


def project_snapshot(db: Session, project_id: UUID, snapshot_id: UUID | None) -> ProjectSnapshot:
    query = select(ProjectSnapshot).where(ProjectSnapshot.project_id == project_id)
    if snapshot_id is not None:
        query = query.where(ProjectSnapshot.id == snapshot_id)
    result = db.scalar(query.order_by(ProjectSnapshot.created_at.desc(), ProjectSnapshot.id).limit(1))
    if result is None:
        raise APIError(404, "snapshot_not_found", "Снимок не найден.")
    return result


def symbol_for_user(db: Session, symbol_id: UUID, user_id: UUID) -> CodeSymbol:
    result = db.scalar(select(CodeSymbol).join(
        ProjectSnapshot, CodeSymbol.snapshot_id == ProjectSnapshot.id
    ).join(Project, ProjectSnapshot.project_id == Project.id).where(
        CodeSymbol.id == symbol_id, Project.owner_id == user_id,
    ))
    if result is None:
        raise APIError(404, "symbol_not_found", "Сущность не найдена.")
    return result


@router.get("/projects/{project_id}/symbols")
def symbols(
    db: DbSession, project: OwnedProject, snapshot_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    file_id: UUID | None = None,
) -> SymbolPage:
    snapshot = project_snapshot(db, project.id, snapshot_id)
    scope = [CodeSymbol.snapshot_id == snapshot.id]
    if file_id is not None:
        scope.append(CodeSymbol.file_id == file_id)
    items = db.scalars(select(CodeSymbol).where(*scope)
                       .order_by(CodeSymbol.qualified_name, CodeSymbol.id).limit(limit).offset(offset))
    total = db.scalar(select(func.count()).select_from(CodeSymbol).where(*scope)) or 0
    return SymbolPage(items=[SymbolView.model_validate(s) for s in items], total=total)


@router.get("/projects/{project_id}/statistics")
def statistics(db: DbSession, project: OwnedProject, snapshot_id: UUID | None = None) -> dict[str, Any]:
    snapshot = project_snapshot(db, project.id, snapshot_id)
    counts = dict(db.execute(select(SourceFile.parse_status, func.count()).where(
        SourceFile.snapshot_id == snapshot.id
    ).group_by(SourceFile.parse_status)).tuples().all())
    return {
        "status": snapshot.status, "snapshot_id": snapshot.id, "files_by_status": counts,
        "skipped": snapshot.skipped, "symbols": db.scalar(select(func.count()).select_from(
            CodeSymbol
        ).where(CodeSymbol.snapshot_id == snapshot.id)),
        "relations": db.scalar(select(func.count()).select_from(CodeRelation).where(
            CodeRelation.snapshot_id == snapshot.id
        )),
        "unresolved": db.scalar(select(func.count()).select_from(UnresolvedReference).join(
            CodeSymbol, CodeSymbol.id == UnresolvedReference.source_id
        ).where(CodeSymbol.snapshot_id == snapshot.id)),
    }


@router.get("/symbols/{symbol_id}")
def get_symbol(symbol_id: UUID, db: DbSession, auth: ActiveSession) -> SymbolView:
    return SymbolView.model_validate(symbol_for_user(db, symbol_id, auth.user.id))


@router.get("/symbols/{symbol_id}/fragment")
def fragment(symbol_id: UUID, db: DbSession, auth: ActiveSession) -> dict[str, Any]:
    symbol = symbol_for_user(db, symbol_id, auth.user.id)
    file = db.get(SourceFile, symbol.file_id)
    assert file is not None
    return {
        "path": file.relative_path, "snapshot_id": symbol.snapshot_id,
        "start_line": symbol.start_line, "end_line": symbol.end_line,
        "text": "\n".join(file.source_text.split("\n")[symbol.start_line - 1:symbol.end_line]),
    }


@router.get("/symbols/{symbol_id}/relations")
def relations(
    symbol_id: UUID, db: DbSession, auth: ActiveSession,
    direction: Literal["out", "in"] = "out", depth: Annotated[int, Query(ge=1, le=2)] = 1,
) -> dict[str, Any]:
    symbol = symbol_for_user(db, symbol_id, auth.user.id)
    return {
        "items": walk(db, symbol.snapshot_id, symbol.id, depth, incoming=direction == "in"),
        "unresolved": [
            {"expression": r.expression, "kind": r.kind, "line": r.line, "reason": r.reason}
            for r in db.scalars(select(UnresolvedReference).where(
                UnresolvedReference.source_id == symbol.id
            ).order_by(UnresolvedReference.line, UnresolvedReference.id).limit(100))
        ] if direction == "out" else [],
    }
