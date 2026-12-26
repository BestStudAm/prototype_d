from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import APIError
from app.db.session import DbSession
from app.modules.auth.dependencies import ActiveSession, ProtectedSession
from app.modules.prompts.models import Prompt
from app.modules.users.models import User

router = APIRouter(prefix="/prompts", tags=["prompts"])
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160, pattern=r"^[^\x00]+$")]
Content = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]+$",
)]


class PromptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Title
    content: Content


class PromptView(PromptInput):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    slot: int


def prompt_for_user(db: Session, user_id: UUID, prompt_id: UUID, *, lock: bool = False) -> Prompt:
    query = select(Prompt).where(Prompt.id == prompt_id, Prompt.user_id == user_id)
    found = db.scalar(query.with_for_update() if lock else query)
    if found is None:
        raise APIError(404, "prompt_not_found", "Промпт не найден.")
    return found


def freeze_instruction(db: Session, user_id: UUID, prompt_id: UUID | None, instruction: str) -> str:
    if prompt_id is None:
        return instruction
    prompt = prompt_for_user(db, user_id, prompt_id)
    return f"{prompt.content}\n\nУточнение:\n{instruction}" if instruction else prompt.content


@router.get("")
def list_prompts(db: DbSession, auth: ActiveSession) -> list[PromptView]:
    return [PromptView.model_validate(row) for row in db.scalars(
        select(Prompt).where(Prompt.user_id == auth.user.id).order_by(Prompt.slot)
    )]


@router.post("", status_code=201)
def create_prompt(body: PromptInput, db: DbSession, auth: ProtectedSession) -> PromptView:
    user_id = auth.user.id
    db.execute(select(User.id).where(User.id == user_id).with_for_update()).scalar_one()
    occupied = set(db.scalars(select(Prompt.slot).where(Prompt.user_id == user_id)))
    slot = next((i for i in range(1, 4) if i not in occupied), None)
    if slot is None:
        raise APIError(409, "prompt_slots_full", "Все три слота промптов заняты.")
    row = Prompt(user_id=user_id, slot=slot, title=body.title, content=body.content)
    db.add(row)
    db.commit()
    return PromptView.model_validate(row)


@router.patch("/{prompt_id}")
def update_prompt(prompt_id: UUID, body: PromptInput, db: DbSession, auth: ProtectedSession) -> PromptView:
    row = prompt_for_user(db, auth.user.id, prompt_id, lock=True)
    row.title, row.content = body.title, body.content
    db.commit()
    return PromptView.model_validate(row)


@router.delete("/{prompt_id}", status_code=204)
def delete_prompt(prompt_id: UUID, db: DbSession, auth: ProtectedSession) -> Response:
    db.delete(prompt_for_user(db, auth.user.id, prompt_id, lock=True))
    db.commit()
    return Response(status_code=204)
