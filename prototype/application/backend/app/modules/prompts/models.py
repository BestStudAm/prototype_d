from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Prompt(Base):
    __tablename__ = "prompts"
    __table_args__ = (
        CheckConstraint("slot BETWEEN 1 AND 3", name="slot_range"),
        UniqueConstraint("user_id", "slot", name="uq_prompt_user_slot"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    slot: Mapped[int]
    title: Mapped[str] = mapped_column(String(160))
    content: Mapped[str] = mapped_column(String(2000))
