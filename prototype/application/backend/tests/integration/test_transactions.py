from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import Request
from sqlalchemy import Engine, text
from sqlalchemy.pool import QueuePool

from app.db.session import build_session_factory, get_db


def test_dependency_rolls_back_and_releases_connection(postgres_engine: Engine) -> None:
    with postgres_engine.begin() as conn:
        conn.execute(text("CREATE TABLE transaction_probe (id integer PRIMARY KEY)"))
    request = cast(
        Request,
        SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(session_factory=build_session_factory(postgres_engine))
            )
        ),
    )
    try:
        context = get_db(request)
        session = next(context)
        session.execute(text("INSERT INTO transaction_probe VALUES (7)"))
        with pytest.raises(RuntimeError, match="abort"):
            context.throw(RuntimeError("abort"))
        pool = postgres_engine.pool
        assert isinstance(pool, QueuePool)
        assert pool.checkedout() == 0
        with postgres_engine.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM transaction_probe")) == 0
    finally:
        with postgres_engine.begin() as conn:
            conn.execute(text("DROP TABLE transaction_probe"))
