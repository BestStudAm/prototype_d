import asyncio

import httpx

from app.main import app


def get(path: str) -> httpx.Response:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get(path)

    return asyncio.run(request())


def test_health_reports_process_is_alive() -> None:
    response = get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_openapi_describes_health_route() -> None:
    response = get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == "CodeAtlas API"
    assert "200" in schema["paths"]["/health"]["get"]["responses"]


def test_undefined_route_returns_not_found() -> None:
    response = get("/not-a-route")
    assert response.status_code == 404
