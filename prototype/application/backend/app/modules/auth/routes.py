from fastapi import APIRouter, Depends, Request, Response

from app.api.errors import APIError
from app.core.security import csrf_for_session
from app.db.session import DbSession
from app.modules.auth.dependencies import (
    CSRF_HEADER,
    SESSION_COOKIE,
    SESSION_COOKIE_PATH,
    ActiveSession,
    AppSettings,
    ProtectedSession,
)
from app.modules.auth.schemas import LoginRequest, RegisterRequest
from app.modules.auth.service import login_user, register_user, revoke_session
from app.modules.users.schemas import UserPublic

router = APIRouter(prefix="/auth", tags=["auth"])
users_router = APIRouter(prefix="/users", tags=["users"])


def require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise APIError(415, "json_required", "Используйте Content-Type: application/json.")


@router.post("/register", response_model=UserPublic, status_code=201, dependencies=[Depends(require_json)])
def register(body: RegisterRequest, db: DbSession) -> UserPublic:
    return UserPublic.model_validate(register_user(db, body))


@router.post("/login", response_model=UserPublic, dependencies=[Depends(require_json)])
def login(
    body: LoginRequest, request: Request, response: Response, db: DbSession, settings: AppSettings
) -> UserPublic:
    user, token = login_user(db, body, settings.session_ttl_seconds, request.cookies.get(SESSION_COOKIE))
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_seconds,
        path=SESSION_COOKIE_PATH,
        httponly=True,
        secure=settings.environment == "production",
        samesite="lax",
    )
    response.headers[CSRF_HEADER] = csrf_for_session(token)
    response.headers["Cache-Control"] = "no-store"
    return UserPublic.model_validate(user)


@router.post("/logout", status_code=204)
def logout(db: DbSession, auth: ProtectedSession, settings: AppSettings) -> Response:
    revoke_session(db, auth.session)
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.delete_cookie(
        SESSION_COOKIE,
        path=SESSION_COOKIE_PATH,
        secure=settings.environment == "production",
        httponly=True,
        samesite="lax",
    )
    return response


@users_router.get("/me", response_model=UserPublic)
def me(auth: ActiveSession, response: Response) -> UserPublic:
    response.headers[CSRF_HEADER] = csrf_for_session(auth.token)
    response.headers["Cache-Control"] = "no-store"
    return UserPublic.model_validate(auth.user)
