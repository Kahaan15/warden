import pytest
from httpx import AsyncClient

import app.api.health as health_module


async def test_healthz_returns_ok(client: AsyncClient) -> None:
    """GET /healthz returns 200 with status 'ok'."""
    response = await client.get("/healthz")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "version" in data
    assert data["checks"] == {}

async def test_readyz_with_valid_db(client: AsyncClient) -> None:
    """GET /readyz returns 200 when the database is accessible."""
    response = await client.get("/readyz")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["checks"] == {"database": True}

async def test_readyz_reports_db_failure(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /readyz returns 503 when the database check fails."""
    async def mock_check_connection() -> bool:
        return False

    monkeypatch.setattr(health_module, "check_connection", mock_check_connection)

    response = await client.get("/readyz")
    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "degraded"
    assert data["checks"] == {"database": False}
