from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_document_project_id"),
        ForeignKeyConstraint(
            ["id", "current_version_id"], ["document_versions.document_id", "document_versions.id"],
            name="fk_document_current_version", use_alter=True,
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    document_type: Mapped[str] = mapped_column(String(24))
    target_kind: Mapped[str] = mapped_column(String(24))
    target_key: Mapped[str | None] = mapped_column(Text)
    current_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "document_id"], ["documents.project_id", "documents.id"],
            name="fk_version_project_document", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["project_id", "snapshot_id"], ["project_snapshots.project_id", "project_snapshots.id"],
            name="fk_version_project_snapshot",
        ),
        ForeignKeyConstraint(
            ["document_id", "parent_version_id"], ["document_versions.document_id", "document_versions.id"],
            name="fk_version_parent_document",
        ),
        UniqueConstraint("document_id", "version_number", name="uq_document_version_number"),
        UniqueConstraint("document_id", "id", name="uq_version_document_id"),
        UniqueConstraint("snapshot_id", "id", name="uq_version_snapshot_id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    document_id: Mapped[UUID] = mapped_column(Uuid)
    snapshot_id: Mapped[UUID] = mapped_column(Uuid)
    version_number: Mapped[int]
    parent_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    generation_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), unique=True
    )
    content: Mapped[str] = mapped_column(Text)
    change_type: Mapped[str] = mapped_column(String(24))
    author_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    prompt_snapshot: Mapped[str | None] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(String(100))
    generation_settings: Mapped[dict[str, str]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentSource(Base):
    __tablename__ = "document_sources"
    __table_args__ = (
        ForeignKeyConstraint(
            ["snapshot_id", "version_id"], ["document_versions.snapshot_id", "document_versions.id"],
            name="fk_document_source_version_snapshot", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "chunk_id"], ["code_chunks.snapshot_id", "code_chunks.id"],
            name="fk_document_source_chunk_snapshot",
        ),
        UniqueConstraint("version_id", "section_key", "chunk_id", name="uq_document_source_section"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    snapshot_id: Mapped[UUID] = mapped_column(Uuid)
    version_id: Mapped[UUID] = mapped_column(Uuid)
    chunk_id: Mapped[UUID] = mapped_column(Uuid)
    section_key: Mapped[str] = mapped_column(String(64))
    relevance_score: Mapped[float]
    evidence_role: Mapped[str] = mapped_column(String(24))


class DocumentProposal(Base):
    __tablename__ = "document_proposals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "base_version_id"], ["document_versions.document_id", "document_versions.id"],
            name="fk_proposal_base_document", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["project_id", "document_id"], ["documents.project_id", "documents.id"],
            name="fk_proposal_project_document", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["project_id", "target_snapshot_id"], ["project_snapshots.project_id", "project_snapshots.id"],
            name="fk_proposal_project_snapshot",
        ),
        ForeignKeyConstraint(
            ["document_id", "applied_version_id"], ["document_versions.document_id", "document_versions.id"],
            name="fk_proposal_applied_document",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    document_id: Mapped[UUID] = mapped_column(Uuid)
    base_version_id: Mapped[UUID] = mapped_column(Uuid)
    target_snapshot_id: Mapped[UUID] = mapped_column(Uuid)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True)
    replacement: Mapped[str] = mapped_column(Text)
    selection: Mapped[dict[str, int] | None] = mapped_column(JSONB(none_as_null=True))
    applied_version_id: Mapped[UUID | None] = mapped_column(Uuid)
    detail: Mapped[dict[str, object]] = mapped_column(JSONB, server_default="{}")
    status: Mapped[str] = mapped_column(String(24), server_default="pending")


class GenerationSummary(Base):
    __tablename__ = "generation_summaries"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "fingerprint", name="uq_generation_summary"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("project_snapshots.id", ondelete="CASCADE"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict[str, object]] = mapped_column(JSONB)
