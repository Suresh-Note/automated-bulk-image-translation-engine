import asyncio

from httpx import ASGITransport, AsyncClient

from backend.main import app


def test_health_returns_ok():
    async def request_backend():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            home = await client.get("/")
            health = await client.get("/health")
            favicon = await client.get("/favicon.ico")
            return home, health, favicon

    home, health, favicon = asyncio.run(request_backend())
    for response in (home, health):
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    assert favicon.status_code == 204
    assert favicon.content == b""
