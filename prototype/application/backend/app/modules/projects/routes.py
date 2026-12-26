from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.db.session import DbSession
from app.modules.auth.dependencies import ActiveSession, ProtectedSession
from app.modules.projects.dependencies import OwnedProject, WritableProject
from app.modules.projects.schemas import ProjectCreate, ProjectPage, ProjectPatch, ProjectPublic
from app.modules.projects.service import (
    create_project,
    delete_project,
    list_projects,
    update_project,
)

router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("", response_model=ProjectPage)
def list_owned_projects(
    db: DbSession,
    auth: ActiveSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
) -> ProjectPage:
    items, total = list_projects(db, auth.user.id, limit, offset)
    return ProjectPage(items=[ProjectPublic.model_validate(p) for p in items], total=total)


@router.post("", response_model=ProjectPublic, status_code=201)
def create_owned_project(body: ProjectCreate, db: DbSession, auth: ProtectedSession) -> ProjectPublic:
    return ProjectPublic.model_validate(create_project(db, auth.user.id, body))


@router.get("/{project_id}", response_model=ProjectPublic)
def get_project(project: OwnedProject) -> ProjectPublic:
    return ProjectPublic.model_validate(project)


@router.patch("/{project_id}", response_model=ProjectPublic)
def patch_project(body: ProjectPatch, db: DbSession, project: WritableProject) -> ProjectPublic:
    return ProjectPublic.model_validate(update_project(db, project, body))


@router.delete("/{project_id}", status_code=204)
def remove_project(db: DbSession, project: WritableProject) -> Response:
    delete_project(db, project)
    return Response(status_code=204)
