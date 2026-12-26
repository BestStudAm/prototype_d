import hashlib
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.api.errors import APIError


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version_id: UUID
    prompt_id: UUID | None = None
    instruction: Annotated[str, StringConstraints(max_length=600, pattern=r"^[^\x00]*$")] = ""


class RegenerateRequest(RevisionRequest):
    snapshot_id: UUID | None = None


class SelectionRequest(RevisionRequest):
    start_utf16: int = Field(ge=0, le=500_000)
    end_utf16: int = Field(ge=1, le=500_000)
    selected_text: str = Field(min_length=1, max_length=2000)
    selection_hash: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


def split_selection(content: str, start: int, end: int) -> tuple[str, str, str]:
    encoded = content.encode("utf-16-le")
    if not 0 <= start < end <= len(encoded) // 2:
        raise APIError(422, "invalid_selection", "Диапазон выделения вне сохранённого текста.")
    try:
        return (
            encoded[:start * 2].decode("utf-16-le"), encoded[start * 2:end * 2].decode("utf-16-le"),
            encoded[end * 2:].decode("utf-16-le"),
        )
    except UnicodeError:
        raise APIError(422, "invalid_selection", "Выделение разделяет один символ Unicode.") from None


def selected_parts(content: str, request: SelectionRequest) -> tuple[str, str, str]:
    parts = split_selection(content, request.start_utf16, request.end_utf16)
    if parts[1] != request.selected_text or hashlib.sha256(parts[1].encode()).hexdigest() != request.selection_hash:
        raise APIError(409, "selection_mismatch", "Выделенный текст не совпадает с сохранённой версией.")
    return parts
