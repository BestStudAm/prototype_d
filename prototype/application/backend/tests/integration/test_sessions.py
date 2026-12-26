import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine, select, update

from app.core.security import session_token_hash
from app.modules.auth.dependencies import CSRF_HEADER, SESSION_COOKIE
from app.modules.auth.models import UserSession

AUTH = "/api/v1/auth"
ME = "/api/v1/users/me"
CREDS = {"email": "owner@example.com", "password": "a-local-test-password"}


async def register(client: AsyncClient) -> None:
    response = await client.post(f"{AUTH}/register", json={**CREDS, "display_name": "Owner"})
    assert response.status_code == 201


def test_login_logout_csrf_and_cookie_rotation(api_app: FastAPI, postgres_engine: Engine) -> None:
    async def scenario() -> None:
        transport = ASGITransport(app=api_app)
        async with (
            api_app.router.lifespan_context(api_app),
            AsyncClient(transport=transport, base_url="http://test") as client,
            AsyncClient(transport=transport, base_url="http://test") as other,
        ):
            assert (await client.get(ME)).status_code == 401
            await register(client)
            invalid = await client.post(f"{AUTH}/login", json={**CREDS, "password": "incorrect"})
            unknown = await client.post(
                f"{AUTH}/login", json={**CREDS, "email": "unknown@example.com"}
            )
            assert invalid.status_code == unknown.status_code == 401
            assert invalid.json()["code"] == unknown.json()["code"] == "invalid_credentials"
            assert "set-cookie" not in invalid.headers
            plain_login = await client.post(
                f"{AUTH}/login", content="{}", headers={"Content-Type": "text/plain"}
            )
            assert plain_login.status_code == 415

            first = await client.post(f"{AUTH}/login", json=CREDS)
            assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
            cookie = first.headers["set-cookie"].lower()
            assert all(flag in cookie for flag in (
                "httponly", "samesite=lax", "max-age=28800", "path=/api/v1",
            ))
            assert "secure" not in cookie
            first_token = client.cookies[SESSION_COOKIE]
            assert first_token not in first.text
            first_csrf = first.headers[CSRF_HEADER]
            me = await client.get(ME)
            assert me.json()["email"] == CREDS["email"] and me.headers[CSRF_HEADER] == first_csrf
            assert (await client.post(f"{AUTH}/logout")).status_code == 403

            second = await client.post(f"{AUTH}/login", json=CREDS)
            assert second.status_code == 200
            token = client.cookies[SESSION_COOKIE]
            assert token != first_token and second.headers[CSRF_HEADER] != first_csrf
            assert (await other.get(ME, headers={
                "Cookie": f"{SESSION_COOKIE}={first_token}"
            })).status_code == 401
            with postgres_engine.connect() as conn:
                hashes = conn.scalars(select(UserSession.token_hash)).all()
                assert set(hashes) == {session_token_hash(first_token), session_token_hash(token)}
            assert (await client.post(
                f"{AUTH}/logout", headers={CSRF_HEADER: first_csrf}
            )).status_code == 403

            out = await client.post(f"{AUTH}/logout", headers={CSRF_HEADER: second.headers[CSRF_HEADER]})
            assert out.status_code == 204 and "max-age=0" in out.headers["set-cookie"].lower()
            assert SESSION_COOKIE not in client.cookies
            assert (await other.get(ME, headers={"Cookie": f"{SESSION_COOKIE}={token}"})).status_code == 401

    asyncio.run(scenario())


def test_expiry_and_secure_production_cookie(
    api_app: FastAPI, postgres_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEATLAS_ENVIRONMENT", "production")
    monkeypatch.setenv("CODEATLAS_SESSION_TTL_SECONDS", "120")

    async def scenario() -> None:
        async with (
            api_app.router.lifespan_context(api_app),
            AsyncClient(transport=ASGITransport(app=api_app), base_url="https://test") as client,
        ):
            await register(client)
            start = datetime.now(UTC)
            login = await client.post(f"{AUTH}/login", json=CREDS)
            assert login.status_code == 200
            assert "secure" in login.headers["set-cookie"].lower()
            assert "max-age=120" in login.headers["set-cookie"].lower()
            assert (await client.get(ME)).status_code == 200
            with postgres_engine.begin() as conn:
                expires = conn.scalar(select(UserSession.expires_at))
                assert expires is not None
                assert start + timedelta(seconds=120) <= expires
                conn.execute(update(UserSession).values(expires_at=start - timedelta(seconds=1)))
            assert (await client.get(ME)).status_code == 401

    asyncio.run(scenario())
