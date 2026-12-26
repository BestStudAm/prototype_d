from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, ForeignKeyConstraint, Index, String, Text, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CodeSymbol(Base):
    __tablename__ = "code_symbols"
    __table_args__ = (
        ForeignKeyConstraint(["snapshot_id", "file_id"], ["source_files.snapshot_id", "source_files.id"],
                             name="fk_symbol_file_snapshot", ondelete="CASCADE"),
        ForeignKeyConstraint(["snapshot_id", "parent_id"], ["code_symbols.snapshot_id", "code_symbols.id"],
                             name="fk_symbol_parent_snapshot", ondelete="CASCADE"),
        UniqueConstraint("snapshot_id", "id", name="uq_symbol_snapshot_id"),
        UniqueConstraint("file_id", "symbol_key", name="uq_symbol_file_key"),
        Index("ix_symbol_qualified", "snapshot_id", "qualified_name"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    snapshot_id: Mapped[UUID] = mapped_column(Uuid)
    file_id: Mapped[UUID] = mapped_column(Uuid)
    parent_id: Mapped[UUID | None] = mapped_column(Uuid)
    symbol_key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    qualified_name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(24))
    signature: Mapped[str] = mapped_column(Text)
    docstring: Mapped[str | None] = mapped_column(Text)
    start_line: Mapped[int]
    end_line: Mapped[int]
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB)


class CodeRelation(Base):
    __tablename__ = "code_relations"
    __table_args__ = (
        ForeignKeyConstraint(["snapshot_id", "source_id"], ["code_symbols.snapshot_id", "code_symbols.id"],
                             name="fk_relation_source_snapshot", ondelete="CASCADE"),
        ForeignKeyConstraint(["snapshot_id", "target_id"], ["code_symbols.snapshot_id", "code_symbols.id"],
                             name="fk_relation_target_snapshot", ondelete="CASCADE"),
        UniqueConstraint("source_id", "target_id", "kind", "line", name="uq_relation_edge"),
        Index("ix_relation_reverse", "target_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    snapshot_id: Mapped[UUID] = mapped_column(Uuid)
    source_id: Mapped[UUID] = mapped_column(Uuid)
    target_id: Mapped[UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(24))
    line: Mapped[int]
    confidence: Mapped[str] = mapped_column(String(24))


class UnresolvedReference(Base):
    __tablename__ = "unresolved_references"
    __table_args__ = (
        UniqueConstraint("source_id", "expression", "kind", "line", name="uq_unresolved_site"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    source_id: Mapped[UUID] = mapped_column(ForeignKey("code_symbols.id", ondelete="CASCADE"))
    expression: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(24))
    line: Mapped[int]
    reason: Mapped[str] = mapped_column(String(24))
