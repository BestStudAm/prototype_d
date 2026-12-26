from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import Project, User, UserSession
from app.modules.users.schemas import UserPublic


@pytest.fixture
def db(postgres_engine: Engine) -> Iterator[Session]:
    Base.metadata.create_all(postgres_engine)
    try:
        with Session(postgres_engine) as session:
            yield session
    finally:
        Base.metadata.drop_all(postgres_engine)


def test_uuid_defaults_owner_and_public_serialization(db: Session) -> None:
    user = User(email="owner@example.com", display_name="Owner", password_hash="fixture")
    db.add(user)
    db.flush()
    project = Project(owner_id=user.id, name="Demo", repository_url="https://github.com/x/y")
    session = UserSession(
        user_id=user.id, token_hash="a" * 64, expires_at=datetime.now(UTC) + timedelta(hours=1)
    )
    db.add_all([project, session])
    db.flush()
    assert project.owner_id == session.user_id == user.id
    assert len({user.id, project.id, session.id}) == 3
    assert project.status == "created" and project.default_branch == "main"
    assert project.created_at.tzinfo is not None
    assert set(UserPublic.model_validate(user).model_dump()) == {
        "id", "email", "display_name", "created_at"
    }


def test_duplicate_email_is_rejected_by_postgres(db: Session) -> None:
    db.add_all([
        User(email="same@example.com", display_name="One", password_hash="fixture"),
        User(email="same@example.com", display_name="Two", password_hash="fixture"),
    ])
    with pytest.raises(IntegrityError):
        db.flush()


@pytest.mark.parametrize("record_type", ["project", "session"])
def test_owner_foreign_key_is_required(db: Session, record_type: str) -> None:
    missing = uuid4()
    if record_type == "project":
        db.add(Project(owner_id=missing, name="Demo", repository_url="https://github.com/x/y"))
    else:
        db.add(UserSession(user_id=missing, token_hash="b" * 64, expires_at=datetime.now(UTC)))
    with pytest.raises(IntegrityError):
        db.flush()
