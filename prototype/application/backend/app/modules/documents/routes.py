from datetime import datetime
from typing import Annotated, Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.api.errors import APIError
from app.db.session import DbSession
from app.modules.analysis.models import CodeSymbol
from app.modules.auth.dependencies import ActiveSession, ProtectedSession
from app.modules.documents.models import Document, DocumentProposal, DocumentSource, DocumentVersion
from app.modules.documents.proposals import ProposalDetail
from app.modules.documents.selection import (
    RegenerateRequest,
    SelectionRequest,
    selected_parts,
    split_selection,
)
from app.modules.documents.versions import append_version, require_base, version_by_id
from app.modules.generation.render import source_url
from app.modules.generation.schemas import GenerateRequest
from app.modules.git_import.models import ProjectSnapshot, SourceFile
from app.modules.git_import.routes import JobAccepted
from app.modules.indexing.models import CodeChunk
from app.modules.jobs.service import enqueue
from app.modules.projects.dependencies import OwnedProject, WritableProject
from app.modules.projects.models import Project
from app.modules.prompts.routes import freeze_instruction
from app.modules.retrieval.routes import require_ready
from app.modules.retrieval.search import Hit

router = APIRouter(tags=["documents"])


class DocumentView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    project_id: UUID
    target_kind: str
    target_key: str | None
    document_type: str
    current_version_id: UUID | None
    created_at: datetime


class DocumentPage(BaseModel):
    items: list[DocumentView]
    total: int


class VersionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    snapshot_id: UUID
    version_number: int
    model_name: str | None
    content: str
    created_at: datetime


class DocumentDetail(DocumentView):
    version: VersionView


class BaseChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version_id: UUID


class SaveDocument(BaseChange):
    content: str = Field(max_length=250_000)


class HistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    version_number: int
    parent_version_id: UUID | None
    snapshot_id: UUID
    author_id: UUID
    change_type: str
    created_at: datetime
    commit_sha: str


class HistoryPage(BaseModel):
    items: list[HistoryItem]
    total: int


class ProposalView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    base_version_id: UUID
    target_snapshot_id: UUID
    applied_version_id: UUID | None
    replacement: str
    selection: dict[str, int] | None
    status: str


def _owned(db: DbSession, doc_id: UUID, user_id: UUID, *, lock: bool = False) -> Document:
    query = select(Document).join(Project, Project.id == Document.project_id).where(
        Project.owner_id == user_id, Document.id == doc_id, Document.deleted_at.is_(None)
    )
    if lock:
        query = query.with_for_update(of=Document)
    row = db.scalar(query)
    if row is None:
        raise APIError(404, "document_not_found", "Документ не найден.")
    return row


@router.post("/projects/{project_id}/documents/generate", status_code=202)
def request_generation(
    body: GenerateRequest, db: DbSession, project: WritableProject,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> JobAccepted:
    snapshot = require_ready(db, project, body.snapshot_id)
    target = body.target_key
    if target is not None:
        if body.target_kind == "file":
            file = db.get(SourceFile, target)
            valid = file is not None and file.snapshot_id == snapshot.id
        else:
            symbol = db.get(CodeSymbol, target)
            valid = symbol is not None and symbol.snapshot_id == snapshot.id and (
                symbol.kind == body.target_kind
                or (body.target_kind == "method" and symbol.kind == "property")
            )
        if not valid:
            raise APIError(404, "target_not_found", "Цель не найдена в данном снимке.")
    frozen = body.model_copy(update={"snapshot_id": snapshot.id})
    instruction = freeze_instruction(db, project.owner_id, body.prompt_id, body.instruction)
    try:
        job = enqueue(
            db, user_id=project.owner_id, project_id=project.id, job_type="generate_document",
            payload={"project_id": str(project.id), "repository_url": snapshot.origin_url or project.repository_url,
                     "request": frozen.model_dump(mode="json"), "instruction_snapshot": instruction},
            idempotency_key=key,
        )
    except ValueError:
        raise APIError(422, "invalid_key", "Недопустимый ключ идемпотентности.") from None
    db.commit()
    return JobAccepted(job_id=job.id, status=job.status)


@router.get("/projects/{project_id}/documents")
def list_documents(
    db: DbSession, project: OwnedProject, limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> DocumentPage:
    where = (Document.project_id == project.id, Document.deleted_at.is_(None))
    rows = db.scalars(select(Document).where(*where)
                      .order_by(Document.created_at.desc(), Document.id).limit(limit).offset(offset))
    total = db.scalar(select(func.count()).select_from(Document).where(*where)) or 0
    return DocumentPage(items=[DocumentView.model_validate(doc) for doc in rows], total=total)


@router.get("/documents/{doc_id}")
def read_document(doc_id: UUID, db: DbSession, auth: ActiveSession) -> DocumentDetail:
    doc = _owned(db, doc_id, auth.user.id)
    version = db.get(DocumentVersion, doc.current_version_id) if doc.current_version_id else None
    if version is None:
        raise APIError(409, "version_unavailable", "Текущая версия недоступна.")
    return DocumentDetail(
        **DocumentView.model_validate(doc).model_dump(), version=VersionView.model_validate(version)
    )


@router.delete("/documents/{doc_id}", status_code=204)
def remove_document(doc_id: UUID, db: DbSession, auth: ProtectedSession) -> Response:
    doc = _owned(db, doc_id, auth.user.id, lock=True)
    doc.deleted_at = db.execute(select(func.now())).scalar_one()
    db.commit()
    return Response(status_code=204)


@router.patch("/documents/{doc_id}")
def save_document(doc_id: UUID, body: SaveDocument, db: DbSession, auth: ProtectedSession) -> VersionView:
    doc = _owned(db, doc_id, auth.user.id, lock=True)
    base = require_base(db, doc, body.base_version_id)
    content = body.content.replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in content:
        raise APIError(422, "invalid_markdown", "Markdown содержит недопустимый символ.")
    row = append_version(db, doc, base, base, content, auth.user.id, "edit", copy_sources=False)
    db.commit()
    return VersionView.model_validate(row)


@router.get("/documents/{doc_id}/versions")
def history(
    doc_id: UUID, db: DbSession, auth: ActiveSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> HistoryPage:
    doc = _owned(db, doc_id, auth.user.id)
    scope = DocumentVersion.document_id == doc.id
    fields = (*[getattr(DocumentVersion, key) for key in HistoryItem.model_fields if key != "commit_sha"],
              ProjectSnapshot.commit_sha)
    rows = db.execute(select(*fields).join(ProjectSnapshot, ProjectSnapshot.id == DocumentVersion.snapshot_id)
                      .where(scope).order_by(DocumentVersion.version_number.desc()).offset(offset).limit(limit))
    count = db.scalar(select(func.count()).select_from(DocumentVersion).where(scope)) or 0
    return HistoryPage(items=[HistoryItem.model_validate(row) for row in rows.mappings()], total=count)


@router.get("/documents/{doc_id}/versions/{version_id}")
def read_version(doc_id: UUID, version_id: UUID, db: DbSession, auth: ActiveSession) -> VersionView:
    return VersionView.model_validate(version_by_id(db, _owned(db, doc_id, auth.user.id), version_id))


@router.post("/documents/{doc_id}/versions/{version_id}/restore", status_code=201)
def restore_version(
    doc_id: UUID, version_id: UUID, body: BaseChange, db: DbSession, auth: ProtectedSession,
) -> VersionView:
    doc = _owned(db, doc_id, auth.user.id, lock=True)
    base = require_base(db, doc, body.base_version_id)
    original = version_by_id(db, doc, version_id)
    created = append_version(db, doc, base, original, original.content, auth.user.id, "restore", copy_sources=True)
    db.commit()
    return VersionView.model_validate(created)


@router.get("/documents/{doc_id}/sources")
def sources(doc_id: UUID, db: DbSession, auth: ActiveSession,
            version_id: UUID | None = None) -> list[dict[str, Any]]:
    doc = _owned(db, doc_id, auth.user.id)
    version_id = version_id or doc.current_version_id
    version = db.scalar(select(DocumentVersion).where(
        DocumentVersion.id == version_id, DocumentVersion.document_id == doc.id,
    ))
    if version is None:
        raise APIError(404, "version_not_found", "Версия не найдена.")
    snapshot = db.get(ProjectSnapshot, version.snapshot_id)
    assert snapshot is not None
    repository = version.generation_settings.get("repository_url") or snapshot.origin_url
    result = []
    for cited, chunk, path in db.execute(select(DocumentSource, CodeChunk, SourceFile.relative_path)
        .join(CodeChunk, CodeChunk.id == DocumentSource.chunk_id)
        .join(SourceFile, SourceFile.id == CodeChunk.file_id)
        .where(DocumentSource.version_id == version.id, DocumentSource.snapshot_id == snapshot.id)
        .order_by(DocumentSource.section_key, SourceFile.relative_path, CodeChunk.start_line)):
        hit = Hit(chunk_id=chunk.id, symbol_id=chunk.symbol_id, path=path, start_line=chunk.start_line,
                  end_line=chunk.end_line, content="", score=cited.relevance_score, reasons=[])
        result.append({
            "chunk_id": chunk.id, "section_key": cited.section_key, "path": path,
            "start_line": chunk.start_line, "end_line": chunk.end_line,
            "commit_sha": snapshot.commit_sha, "url": source_url(repository, snapshot.commit_sha, hit)
            if repository else None,
        })
    return result


@router.get("/documents/{doc_id}/export", response_class=Response)
def export_document(doc_id: UUID, db: DbSession, auth: ActiveSession, version_id: UUID | None = None) -> Response:
    doc = _owned(db, doc_id, auth.user.id)
    row = version_by_id(db, doc, version_id or doc.current_version_id)
    name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in doc.title).strip()[:80] or "document"
    return Response(
        row.content, media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=\"document.md\"; filename*=UTF-8''{quote(name)}.md"},
    )


IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"\S")]


@router.post("/documents/{doc_id}/rewrite-selection", status_code=202)
def rewrite(
    doc_id: UUID, body: SelectionRequest, db: DbSession, auth: ProtectedSession, key: IdempotencyKey,
) -> JobAccepted:
    doc = _owned(db, doc_id, auth.user.id, lock=True)
    base = require_base(db, doc, body.base_version_id)
    selected_parts(base.content, body)
    job = enqueue(
        db, user_id=auth.user.id, project_id=doc.project_id, job_type="rewrite_selection", idempotency_key=key,
        payload={"document_id": str(doc.id), "project_id": str(doc.project_id),
                 "request": body.model_dump(mode="json"),
                 "instruction_snapshot": freeze_instruction(db, auth.user.id, body.prompt_id, body.instruction)},
    )
    db.commit()
    return JobAccepted(job_id=job.id, status=job.status)


@router.post("/documents/{doc_id}/regenerate", status_code=202)
def regenerate(
    doc_id: UUID, body: RegenerateRequest, db: DbSession, auth: ProtectedSession, key: IdempotencyKey,
) -> JobAccepted:
    doc = _owned(db, doc_id, auth.user.id, lock=True)
    base = require_base(db, doc, body.base_version_id)
    project = db.get(Project, doc.project_id)
    assert project is not None
    snapshot = require_ready(db, project, body.snapshot_id or base.snapshot_id)
    target = None
    if doc.target_kind == "file":
        target = db.scalar(select(SourceFile.id).where(
            SourceFile.snapshot_id == snapshot.id, SourceFile.relative_path == doc.target_key
        ))
    elif doc.target_kind != "project":
        matches = list(db.scalars(select(CodeSymbol.id).where(
            CodeSymbol.snapshot_id == snapshot.id, CodeSymbol.qualified_name == doc.target_key,
            CodeSymbol.kind.in_(["method", "property"] if doc.target_kind == "method" else [doc.target_kind]),
        ).limit(2)))
        target = matches[0] if len(matches) == 1 else None
    if target is None and doc.target_kind != "project":
        raise APIError(409, "target_not_available", "Цель отсутствует или неоднозначна в выбранном снимке.")
    request = GenerateRequest.model_validate({
        "target_kind": doc.target_kind, "target_key": target, "snapshot_id": snapshot.id,
        "document_type": doc.document_type, "title": doc.title, "prompt_id": body.prompt_id,
        "instruction": body.instruction,
    })
    job = enqueue(
        db, user_id=auth.user.id, project_id=project.id, job_type="regenerate_document", idempotency_key=key,
        payload={"project_id": str(project.id), "repository_url": snapshot.origin_url or project.repository_url,
                 "request": request.model_dump(mode="json"),
                 "instruction_snapshot": freeze_instruction(db, auth.user.id, body.prompt_id, body.instruction),
                 "proposal": {"document_id": str(doc.id), "base_version_id": str(base.id)}},
    )
    db.commit()
    return JobAccepted(job_id=job.id, status=job.status)


def _proposal(db: DbSession, doc: Document, proposal_id: UUID) -> DocumentProposal:
    row = db.scalar(select(DocumentProposal).where(
        DocumentProposal.document_id == doc.id, DocumentProposal.id == proposal_id,
    ))
    if row is None:
        raise APIError(404, "proposal_not_found", "Предложение не найдено.")
    return row


@router.get("/documents/{doc_id}/proposals/{proposal_id}")
def read_proposal(doc_id: UUID, proposal_id: UUID, db: DbSession, auth: ActiveSession) -> ProposalView:
    return ProposalView.model_validate(_proposal(db, _owned(db, doc_id, auth.user.id), proposal_id))


@router.post("/documents/{doc_id}/proposals/{proposal_id}/reject")
def reject_proposal(doc_id: UUID, proposal_id: UUID, db: DbSession, auth: ProtectedSession) -> ProposalView:
    row = _proposal(db, _owned(db, doc_id, auth.user.id, lock=True), proposal_id)
    if row.status == "applied":
        raise APIError(409, "proposal_applied", "Предложение уже применено.")
    row.status = "rejected"
    db.commit()
    return ProposalView.model_validate(row)


@router.post("/documents/{doc_id}/proposals/{proposal_id}/apply")
def apply_proposal(doc_id: UUID, proposal_id: UUID, db: DbSession, auth: ProtectedSession) -> VersionView:
    doc = _owned(db, doc_id, auth.user.id, lock=True)
    row = _proposal(db, doc, proposal_id)
    if row.applied_version_id is not None:
        return VersionView.model_validate(version_by_id(db, doc, row.applied_version_id))
    if row.status != "pending":
        raise APIError(409, "proposal_rejected", "Предложение отклонено.")
    base = require_base(db, doc, row.base_version_id)
    if row.selection:
        before, _, after = split_selection(
            base.content, row.selection["start_utf16"], row.selection["end_utf16"]
        )
        content = before + row.replacement + after
    else:
        content = row.replacement
    if len(content) > 250_000:
        raise APIError(422, "markdown_too_large", "Результат превышает размер документа.")
    created = append_version(db, doc, base, base, content, auth.user.id,
                             "rewrite" if row.selection else "regenerate", copy_sources=False)
    created.snapshot_id = row.target_snapshot_id
    detail = ProposalDetail.model_validate(row.detail)
    created.model_name = detail.model
    created.prompt_snapshot = detail.instruction or None
    created.generation_settings = detail.settings
    for citation in detail.sources:
        db.add(DocumentSource(
            version_id=created.id, snapshot_id=created.snapshot_id, **citation.model_dump(),
        ))
    row.status = "applied"
    row.applied_version_id = created.id
    db.commit()
    return VersionView.model_validate(created)
