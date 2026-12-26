import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from psycopg.errors import UniqueViolation
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.errors import APIError
from app.core.security import (
    hash_password,
    new_session_token,
    session_token_hash,
    valid_session_token,
    verify_password,
)
from app.modules.auth.models import UserSession
from app.modules.auth.schemas import LoginRequest, RegisterRequest
from app.modules.users.models import User


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def register_user(db: Session, request: RegisterRequest) -> User:
    user = User(
        email=normalize_email(request.email),
        display_name=request.display_name,
        password_hash=hash_password(request.password.get_secret_value()),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        if (
            isinstance(error.orig, UniqueViolation)
            and error.orig.diag.constraint_name == "uq_users_email"
        ):
            raise APIError(409, "email_in_use", "Этот адрес уже зарегистрирован.") from None
        raise
    return user


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return hash_password(secrets.token_urlsafe(32))


def find_session(db: Session, token: str | None) -> tuple[UserSession, User] | None:
    if token is None or not valid_session_token(token):
        return None
    row = db.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(
            UserSession.token_hash == session_token_hash(token),
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > datetime.now(UTC),
            User.is_active.is_(True),
        )
    ).one_or_none()
    return (row[0], row[1]) if row is not None else None


def login_user(
    db: Session, request: LoginRequest, ttl_seconds: int, previous_token: str | None
) -> tuple[User, str]:
    user = db.scalar(select(User).where(User.email == normalize_email(request.email)))
    candidate_hash = user.password_hash if user is not None else _dummy_hash()
    valid = verify_password(request.password.get_secret_value(), candidate_hash)
    if user is None or not valid or not user.is_active:
        raise APIError(401, "invalid_credentials", "Неверный адрес или пароль.")

    now = datetime.now(UTC)
    old_session = find_session(db, previous_token)
    if old_session is not None:
        old_session[0].revoked_at = now

    token = new_session_token()
    db.add(UserSession(
        user_id=user.id,
        token_hash=session_token_hash(token),
        expires_at=now + timedelta(seconds=ttl_seconds),
    ))
    db.commit()
    return user, token


def revoke_session(db: Session, session: UserSession) -> None:
    session.revoked_at = datetime.now(UTC)
    db.commit()
