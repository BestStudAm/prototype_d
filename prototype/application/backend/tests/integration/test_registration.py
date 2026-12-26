import asyncio

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine, select

from app.core.security import verify_password
from app.modules.users.models import User


def test_registration_normalizes_address_and_stores_only_hash(
    api_app: FastAPI, postgres_engine: Engine
) -> None:
    async def scenario() -> None:
        async with (
            api_app.router.lifespan_context(api_app),
            AsyncClient(transport=ASGITransport(app=api_app), base_url="http://test") as client,
        ):
            body = {
                "email": "  Owner@EXAMPLE.COM  ",
                "display_name": " Owner ",
                "password": "a-local-test-password",
            }
            response = await client.post("/api/v1/auth/register", json=body)
            assert response.status_code == 201, response.text
            assert response.json()["email"] == "owner@example.com"
            assert response.json()["display_name"] == "Owner"
            assert "password" not in response.text
            duplicate = await client.post(
                "/api/v1/auth/register", json={**body, "email": "owner@example.com"}
            )
            assert duplicate.status_code == 409
            assert duplicate.json()["code"] == "email_in_use"
            assert "password" not in duplicate.text
            invalid = await client.post(
                "/api/v1/auth/register", json={**body, "password": "secret"}
            )
            assert invalid.status_code == 422 and "secret" not in invalid.text
            with postgres_engine.connect() as conn:
                hash_value = conn.execute(select(User.password_hash)).scalar_one()
                assert hash_value.startswith("$argon2id$")
                assert verify_password(body["password"], hash_value)
                assert not verify_password("not-the-password", hash_value)

    asyncio.run(scenario())
