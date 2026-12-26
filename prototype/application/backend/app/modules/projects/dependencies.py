from typing import Annotated
from uuid import UUID

from fastapi import Depends

from app.db.session import DbSession
from app.modules.auth.dependencies import ActiveSession, ProtectedSession
from app.modules.projects.models import Project
from app.modules.projects.service import load_owned_project


def require_owned_project(project_id: UUID, auth: ActiveSession, db: DbSession) -> Project:
    return load_owned_project(db, auth.user.id, project_id)


OwnedProject = Annotated[Project, Depends(require_owned_project)]


def require_writable_project(project_id: UUID, auth: ProtectedSession, db: DbSession) -> Project:
    return load_owned_project(db, auth.user.id, project_id)


WritableProject = Annotated[Project, Depends(require_writable_project)]
