import asyncio
import socket
import subprocess
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.modules.projects.models import Project

AUTH = "/api/v1/auth"
PROJECTS = "/api/v1/projects"
PASSWORD = "a-local-test-password"


async def register_and_login(client: AsyncClient, email: str) -> dict[str, str]:
    creds = {"email": email, "password": PASSWORD}
    signup = await client.post(f"{AUTH}/register", json={**creds, "display_name": "Developer"})
    assert signup.status_code == 201
    login = await client.post(f"{AUTH}/login", json=creds)
    assert login.status_code == 200
    return {"id": login.json()["id"], "csrf": login.headers["X-CSRF-Token"]}


def test_direct_id_is_scoped_to_owner(api_app: FastAPI, postgres_engine: Engine) -> None:
    async def scenario() -> None:
        transport = ASGITransport(app=api_app)
        async with (
            api_app.router.lifespan_context(api_app),
            AsyncClient(transport=transport, base_url="http://test") as owner,
            AsyncClient(transport=transport, base_url="http://test") as outsider,
        ):
            account = await register_and_login(owner, "owner@example.com")
            with Session(postgres_engine, expire_on_commit=False) as db:
                project = Project(
                    owner_id=UUID(account["id"]),
                    name="Private name",
                    repository_url="https://github.com/x/y",
                )
                db.add(project)
                db.commit()
                path = f"{PROJECTS}/{project.id}"
            assert (await outsider.get(path)).status_code == 401
            await register_and_login(outsider, "other@example.com")
            foreign = await outsider.get(path)
            missing = await outsider.get(f"{PROJECTS}/{uuid4()}")
            assert foreign.status_code == missing.status_code == 404
            assert foreign.json()["code"] == missing.json()["code"] == "project_not_found"
            assert "Private name" not in foreign.text
            owned = await owner.get(path)
            assert owned.status_code == 200 and owned.json()["name"] == "Private name"

    asyncio.run(scenario())


def test_project_crud_pagination_and_cross_account_writes(
    api_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbid_network_or_import(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Project metadata must not perform Git import or network access")

    async def scenario() -> None:
        transport = ASGITransport(app=api_app)
        async with (
            api_app.router.lifespan_context(api_app),
            AsyncClient(transport=transport, base_url="http://test") as owner,
            AsyncClient(transport=transport, base_url="http://test") as outsider,
        ):
            account = await register_and_login(owner, "alice@example.com")
            other_account = await register_and_login(outsider, "bob@example.com")
            signed = {"X-CSRF-Token": account["csrf"]}
            other_signed = {"X-CSRF-Token": other_account["csrf"]}
            body = {"name": "First", "repository_url": "https://github.com/x/y.git"}

            assert (await owner.post(PROJECTS, json=body)).status_code == 403
            with monkeypatch.context() as local:
                local.setattr(subprocess, "Popen", forbid_network_or_import)
                local.setattr(socket, "getaddrinfo", forbid_network_or_import)
                local.setattr(socket, "create_connection", forbid_network_or_import)
                first = await owner.post(PROJECTS, json=body, headers=signed)
            assert first.status_code == 201 and first.json()["status"] == "created"
            assert first.json()["owner_id"] == account["id"]
            path = f"{PROJECTS}/{first.json()['id']}"

            second = await owner.post(PROJECTS, json={**body, "name": "Second"}, headers=signed)
            assert second.status_code == 201
            other_project = await outsider.post(
                PROJECTS, json={**body, "name": "Other owner"}, headers=other_signed
            )
            assert other_project.status_code == 201
            page_one = await owner.get(PROJECTS, params={"limit": 1})
            page_two = await owner.get(PROJECTS, params={"limit": 1, "offset": 1})
            assert page_one.json()["total"] == page_two.json()["total"] == 2
            assert {
                page_one.json()["items"][0]["id"], page_two.json()["items"][0]["id"]
            } == {first.json()["id"], second.json()["id"]}
            others = await outsider.get(PROJECTS)
            assert others.json()["total"] == 1
            assert others.json()["items"][0]["id"] == other_project.json()["id"]

            assert (await outsider.patch(path, json={"name": "Changed"}, headers=other_signed)).status_code == 404
            assert (await outsider.delete(path, headers=other_signed)).status_code == 404
            assert (await owner.get(path)).json()["name"] == "First"
            assert (await owner.patch(path, json={"name": "Changed"})).status_code == 403
            for invalid in (
                {}, {"name": None}, {"owner_id": other_account["id"]},
                {"repository_url": "https://name:hidden-value@github.com/x/y"},
            ):
                failed = await owner.patch(path, json=invalid, headers=signed)
                assert failed.status_code == 422 and "hidden-value" not in failed.text

            patched = await owner.patch(
                path, json={"name": "Updated", "default_branch": "develop"}, headers=signed
            )
            assert patched.status_code == 200 and patched.json()["name"] == "Updated"
            assert patched.json()["default_branch"] == "develop"
            assert patched.json()["owner_id"] == account["id"]
            assert (await owner.get(PROJECTS, params={"limit": 0})).status_code == 422
            assert (await owner.delete(path, headers=signed)).status_code == 204
            assert (await owner.get(path)).status_code == 404
            assert (await outsider.get(PROJECTS)).json()["total"] == 1

    asyncio.run(scenario())
