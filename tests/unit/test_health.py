"""Health and readiness endpoint tests (§7.1).

``/readyz`` is defined as "200 only if all critical dependencies are reachable".
The audit found it checking the database alone, so a containerised Warden whose
every Docker call failed with "permission denied" still reported ``200 ok`` —
and the README tells operators to verify their deployment with exactly that
call. These tests pin both dependencies, and deliberately stub the Docker probe
so the result does not depend on whether the machine running the suite happens
to have Docker up.
"""

from __future__ import annotations

import typing

import pytest

if typing.TYPE_CHECKING:
    from httpx import AsyncClient

import app.api.health as health_module

# The autouse fixture below stubs ``_docker_reachable``; the two probe tests
# need the real implementation, so capture it at import time.
_real_docker_reachable = health_module._docker_reachable


@pytest.fixture(autouse=True)
def docker_reachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default the Docker probe to healthy; individual tests override it."""

    async def _reachable(request: object) -> bool:
        return True

    monkeypatch.setattr(health_module, "_docker_reachable", _reachable)


def _set_docker(monkeypatch: pytest.MonkeyPatch, reachable: bool) -> None:
    """Force the Docker readiness probe to a known value."""

    async def _probe(request: object) -> bool:
        return reachable

    monkeypatch.setattr(health_module, "_docker_reachable", _probe)


async def test_healthz_returns_ok(client: AsyncClient) -> None:
    """GET /healthz returns 200 with status 'ok' and runs no dependency checks."""
    response = await client.get("/healthz")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "version" in data
    assert data["checks"] == {}


async def test_readyz_ok_when_all_dependencies_are_up(client: AsyncClient) -> None:
    """GET /readyz returns 200 only when database and Docker are both reachable."""
    response = await client.get("/readyz")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["checks"] == {"database": True, "docker": True}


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
    assert data["checks"]["database"] is False


async def test_readyz_reports_docker_failure(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Docker being unreachable is not ready: Warden cannot run a single tool.

    This is the exact false green the audit found in the Compose deployment.
    """
    _set_docker(monkeypatch, False)

    response = await client.get("/readyz")

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "degraded"
    assert data["checks"] == {"database": True, "docker": False}


async def test_readyz_lists_every_critical_dependency(client: AsyncClient) -> None:
    """The readiness payload names each dependency, so failures are diagnosable."""
    response = await client.get("/readyz")

    assert set(response.json()["checks"]) == {"database", "docker"}


async def test_docker_probe_returns_false_without_a_client() -> None:
    """A missing Docker client reads as unreachable rather than raising."""

    class _State:
        docker_client = None

    class _App:
        state = _State()

    class _Request:
        app = _App()

    assert await _real_docker_reachable(_Request()) is False  # type: ignore[arg-type]


async def test_docker_probe_returns_false_when_version_call_fails() -> None:
    """A client that cannot answer reads as unreachable."""

    class _Client:
        client = object()

        async def version(self) -> None:
            raise OSError("socket closed")

    class _Inner:
        async def version(self) -> None:
            raise OSError("socket closed")

    class _Wrapper:
        client = _Inner()

    class _State:
        docker_client = _Wrapper()

    class _App:
        state = _State()

    class _Request:
        app = _App()

    assert await _real_docker_reachable(_Request()) is False  # type: ignore[arg-type]
