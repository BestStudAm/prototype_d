from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import APIError
from app.modules.documents.models import Document, DocumentSource, DocumentVersion


def version_by_id(db: Session, doc: Document, version_id: UUID | None) -> DocumentVersion:
    version = db.scalar(select(DocumentVersion).where(
        DocumentVersion.document_id == doc.id, DocumentVersion.id == version_id,
    ))
    if version is None:
        raise APIError(404, "version_not_found", "Версия не найдена.")
    return version


def require_base(db: Session, doc: Document, base_version_id: UUID) -> DocumentVersion:
    if doc.current_version_id != base_version_id:
        raise APIError(409, "version_conflict", "Документ изменился. Откройте актуальную версию.")
    return version_by_id(db, doc, base_version_id)


def append_version(
    db: Session, doc: Document, base: DocumentVersion, template: DocumentVersion,
    content: str, author_id: UUID, change_type: str, *, copy_sources: bool,
) -> DocumentVersion:
    """Caller holds the document row lock and has checked the expected base."""
    row = DocumentVersion(
        project_id=doc.project_id, document_id=doc.id, snapshot_id=template.snapshot_id,
        parent_version_id=base.id, version_number=base.version_number + 1,
        content=content, change_type=change_type, author_id=author_id,
        prompt_snapshot=template.prompt_snapshot, model_name=template.model_name,
        generation_settings=template.generation_settings,
    )
    db.add(row)
    db.flush()
    if copy_sources:
        db.add_all([
            DocumentSource(snapshot_id=source.snapshot_id, version_id=row.id, chunk_id=source.chunk_id,
                           section_key=source.section_key, relevance_score=source.relevance_score,
                           evidence_role=source.evidence_role)
            for source in db.scalars(select(DocumentSource).where(DocumentSource.version_id == template.id))
        ])
    doc.current_version_id = row.id
    return row
