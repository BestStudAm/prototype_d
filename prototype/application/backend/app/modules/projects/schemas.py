from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    HttpUrl,
    StringConstraints,
    field_validator,
    model_validator,
)

ProjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
BranchName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


def repository_address(value: HttpUrl) -> HttpUrl:
    if value.scheme != "https" or value.username is not None or value.password is not None:
        raise ValueError("Repository address must use HTTPS without credentials")
    if value.query is not None or value.fragment is not None:
        raise ValueError("Repository address cannot contain a query or fragment")
    return value


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ProjectName
    repository_url: HttpUrl
    default_branch: BranchName = "main"
    language: Literal["python"] = "python"

    @field_validator("repository_url")
    @classmethod
    def validate_repository(cls, value: HttpUrl) -> HttpUrl:
        return repository_address(value)


class ProjectPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ProjectName | None = None
    repository_url: HttpUrl | None = None
    default_branch: BranchName | None = None

    @field_validator("repository_url")
    @classmethod
    def validate_repository(cls, value: HttpUrl | None) -> HttpUrl | None:
        return None if value is None else repository_address(value)

    @model_validator(mode="after")
    def reject_empty_patch(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, field) is None for field in self.model_fields_set
        ):
            raise ValueError("Provide at least one project field, without null values")
        return self


class ProjectPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    owner_id: UUID
    name: str
    repository_url: str
    default_branch: str
    language: str
    status: str
    created_at: datetime
    updated_at: datetime


class ProjectPage(BaseModel):
    items: list[ProjectPublic]
    total: int
