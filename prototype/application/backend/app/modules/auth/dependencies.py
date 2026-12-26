from dataclasses import dataclass
from hmac import compare_digest
from typing import Annotated, cast

from fastapi import Cookie, Depends, Header, Request

from app.api.errors import APIError
from app.core.config import Settings
from app.core.security import csrf_for_session
from app.db.session import DbSession
from app.modules.auth.models import UserSession
from app.modules.auth.service import find_session
from app.modules.users.models import User

SESSION_COOKIE = "codeatlas_session"
SESSION_COOKIE_PATH = "/api/v1"
CSRF_HEADER = "X-CSRF-Token"


@dataclass(frozen=True)
class AuthenticatedSession:
    session: UserSession
    user: User
    token: str


def get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def require_session(
    db: DbSession, token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None
) -> AuthenticatedSession:
    result = find_session(db, token)
    if token is None or result is None:
        raise APIError(401, "authentication_required", "Войдите в систему.")
    return AuthenticatedSession(result[0], result[1], token)


ActiveSession = Annotated[AuthenticatedSession, Depends(require_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]


def require_csrf(
    auth: ActiveSession, provided: Annotated[str | None, Header(alias=CSRF_HEADER)] = None
) -> AuthenticatedSession:
    if provided is None or len(provided) != 64 or not provided.isascii() or not compare_digest(
        provided, csrf_for_session(auth.token)
    ):
        raise APIError(403, "invalid_csrf", "Запрос не содержит действительного CSRF-токена.")
    return auth


ProtectedSession = Annotated[AuthenticatedSession, Depends(require_csrf)]
