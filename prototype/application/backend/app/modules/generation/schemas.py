from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Target = Literal["project", "file", "module", "class", "function", "method"]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_kind: Target = "project"
    target_key: UUID | None = None
    snapshot_id: UUID | None = None
    document_type: Literal["overview", "technical", "symbol"] = "overview"
    title: ShortText | None = None
    prompt_id: UUID | None = None
    instruction: Annotated[str, StringConstraints(strip_whitespace=True, max_length=600)] = ""

    @model_validator(mode="after")
    def check_target(self) -> "GenerateRequest":
        if (self.target_kind == "project") != (self.target_key is None):
            raise ValueError("Provide target_key only when documenting a file or symbol")
        return self


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: ShortText
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4500)]
    source_ids: list[UUID] = Field(min_length=1, max_length=12)
    symbol_ids: list[UUID] = Field(default_factory=list, max_length=20)


class GeneratedSections(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sections: list[Section] = Field(min_length=1, max_length=4)
