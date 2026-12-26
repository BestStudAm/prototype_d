from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ProjectSnapshot(Base):
    __tablename__ = "project_snapshots"
    __table_args__ = (
        UniqueConstraint("project_id", "commit_sha", "branch", "analyzer_version",
                         "index_config_hash", name="uq_snapshot_revision"),
        UniqueConstraint("project_id", "id", name="uq_snapshot_project_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    commit_sha: Mapped[str] = mapped_column(String(64))
    branch: Mapped[str] = mapped_column(String(255))
    origin_url: Mapped[str | None] = mapped_column(Text)
    analyzer_version: Mapped[str] = mapped_column(String(64))
    index_config_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))
    skipped: Mapped[dict[str, int]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    embedding_profile: Mapped[str | None] = mapped_column(String(200))


class SourceFile(Base):
    __tablename__ = "source_files"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "relative_path", name="uq_source_snapshot_path"),
        UniqueConstraint("snapshot_id", "id", name="uq_source_snapshot_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("project_snapshots.id", ondelete="CASCADE"))
    relative_path: Mapped[str] = mapped_column(String(1024))
    language: Mapped[str] = mapped_column(String(16))
    content_hash: Mapped[str] = mapped_column(String(64))
    source_text: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int]
    line_count: Mapped[int]
    parse_status: Mapped[str] = mapped_column(String(24), server_default="pending")
    parse_error: Mapped[str | None] = mapped_column(String(255))
