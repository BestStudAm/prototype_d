from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.errors import APIError
from app.modules.projects.models import Project
from app.modules.projects.schemas import ProjectCreate, ProjectPatch


def load_owned_project(db: Session, owner_id: UUID, project_id: UUID) -> Project:
    project = db.scalar(
        select(Project).where(Project.id == project_id, Project.owner_id == owner_id)
    )
    if project is None:
        raise APIError(404, "project_not_found", "Проект не найден.")
    return project


def list_projects(db: Session, owner_id: UUID, limit: int, offset: int) -> tuple[list[Project], int]:
    predicate = Project.owner_id == owner_id
    total = db.scalar(select(func.count()).select_from(Project).where(predicate)) or 0
    items = list(db.scalars(
        select(Project)
        .where(predicate)
        .order_by(Project.created_at.desc(), Project.id.desc())
        .limit(limit)
        .offset(offset)
    ))
    return items, total


def create_project(db: Session, owner_id: UUID, payload: ProjectCreate) -> Project:
    project = Project(
        owner_id=owner_id,
        name=payload.name,
        repository_url=str(payload.repository_url),
        default_branch=payload.default_branch,
        language=payload.language,
    )
    db.add(project)
    db.commit()
    return project


def update_project(db: Session, project: Project, payload: ProjectPatch) -> Project:
    if payload.name is not None:
        project.name = payload.name
    if payload.repository_url is not None:
        project.repository_url = str(payload.repository_url)
    if payload.default_branch is not None:
        project.default_branch = payload.default_branch
    db.commit()
    db.refresh(project)
    return project


def delete_project(db: Session, project: Project) -> None:
    db.delete(project)
    db.commit()
