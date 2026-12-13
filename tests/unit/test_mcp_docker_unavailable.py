"""The MCP server with Docker down: it starts, says so plainly, and does nothing.

It used to crash at launch when Docker was not running, so an MCP client saw only
"server failed to start" with no reason given.
"""

from __future__ import annotations

import json
import typing
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import crud
from app.mcp.server import DOCKER_UNAVAILABLE_MESSAGE, call_tool
from app.tools.docker_client import DockerClientWrapper

if typing.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


def _unreachable_docker() -> MagicMock:
    docker = MagicMock(spec=DockerClientWrapper)
    docker.ensure_connected = AsyncMock(return_value=False)
    return docker


async def test_investigation_is_refused_without_docker(test_engine: AsyncEngine) -> None:
    """No incident is created when it could not be investigated."""
    with (
        patch("app.mcp.server._engine", test_engine),
        patch("app.mcp.server._registry", MagicMock()),
        patch("app.mcp.server._docker_client", _unreachable_docker()),
    ):
        result = await call_tool("start_investigation", {"goal": "backend down"})

    assert result[0].text == DOCKER_UNAVAILABLE_MESSAGE
    async with AsyncSession(test_engine) as session:
        assert list(await crud.list_incidents(session)) == []


async def test_approval_is_refused_without_docker(test_engine: AsyncEngine) -> None:
    """A fix cannot be approved when it could not be executed."""
    with (
        patch("app.mcp.server._engine", test_engine),
        patch("app.mcp.server._registry", MagicMock()),
        patch("app.mcp.server._docker_client", _unreachable_docker()),
    ):
        result = await call_tool(
            "approve_action",
            {"incident_id": "inc_x", "approval_token": "apr_x", "decision": "approve"},
        )

    assert result[0].text == DOCKER_UNAVAILABLE_MESSAGE


async def test_status_still_works_without_docker(test_engine: AsyncEngine) -> None:
    """Reading an incident needs only the database."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        incident = await crud.create_incident(session, "already recorded")
        await session.commit()

    with (
        patch("app.mcp.server._engine", test_engine),
        patch("app.mcp.server._registry", MagicMock()),
        patch("app.mcp.server._docker_client", _unreachable_docker()),
    ):
        result = await call_tool("get_incident_status", {"incident_id": incident.id})

    assert json.loads(result[0].text)["state"] == "RECEIVED"


async def test_failed_connect_closes_its_session() -> None:
    """A failed connection attempt must not leak an open HTTP session."""
    fake = MagicMock()
    fake.version = AsyncMock(side_effect=OSError("daemon not running"))
    fake.close = AsyncMock()

    with patch("app.tools.docker_client.aiodocker.Docker", return_value=fake):
        wrapper = DockerClientWrapper(base_url="npipe://nowhere", managed_prefix="target_")
        assert await wrapper.ensure_connected() is False

    fake.close.assert_awaited_once()
    assert wrapper.client is None
