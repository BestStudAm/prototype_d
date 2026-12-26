from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import ForeignKey, ForeignKeyConstraint, Index, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        UniqueConstraint("project_id", "input_hash", "profile", name="uq_embedding_cache"),
        UniqueConstraint("project_id", "id", name="uq_embedding_project_id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    input_hash: Mapped[str] = mapped_column(String(64))
    profile: Mapped[str] = mapped_column(String(200))
    vector: Mapped[list[float]] = mapped_column(Vector(768))


class CodeChunk(Base):
    __tablename__ = "code_chunks"
    __table_args__ = (
        ForeignKeyConstraint(["snapshot_id", "file_id"], ["source_files.snapshot_id", "source_files.id"],
                             name="fk_chunk_snapshot_file", ondelete="CASCADE"),
        ForeignKeyConstraint(["snapshot_id", "symbol_id"], ["code_symbols.snapshot_id", "code_symbols.id"],
                             name="fk_chunk_snapshot_symbol", ondelete="CASCADE"),
        ForeignKeyConstraint(["project_id", "embedding_id"],
                             ["chunk_embeddings.project_id", "chunk_embeddings.id"],
                             name="fk_chunk_project_embedding", ondelete="CASCADE"),
        ForeignKeyConstraint(["project_id", "snapshot_id"],
                             ["project_snapshots.project_id", "project_snapshots.id"],
                             name="fk_chunk_project_snapshot", ondelete="CASCADE"),
        UniqueConstraint("snapshot_id", "id", name="uq_chunk_snapshot_id"),
        Index("ix_chunk_symbol", "snapshot_id", "symbol_id"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid)
    snapshot_id: Mapped[UUID] = mapped_column(Uuid)
    file_id: Mapped[UUID] = mapped_column(Uuid)
    symbol_id: Mapped[UUID | None] = mapped_column(Uuid)
    embedding_id: Mapped[UUID] = mapped_column(Uuid)
    start_line: Mapped[int]
    end_line: Mapped[int]
    content: Mapped[str] = mapped_column(Text)
    search_text: Mapped[str] = mapped_column(Text)
    size_estimate: Mapped[int]
