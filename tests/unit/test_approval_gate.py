"""Approval-gate enforcement tests (§1.3.2, §10.4, §19.3).

The audit that preceded this work found the gate was metadata only:
``ToolSpec.requires_approval`` was never read at execution time, and a write
tool could be executed with no token by three separate routes — straight off
the registry, through the Executor with ``approval_token=None``, and through
``Orchestrator.run_tool`` during INVESTIGATING, which is the exact path a
Planner-emitted step travels.

This module pins every one of those routes shut. §19.3 singles out the approval
gate as safety-critical code that should be at or near full coverage, because a
bug here is a real-world safety issue rather than a bad test grade.
"""

from __future__ import annotations

import typing
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.orchestrator.executor import Executor
from app.orchestrator.orchestrator import Orchestrator
from app.security.approval import ApprovalRequiredError
from app.tools.base import UnauthorizedWriteError, authorized_write
from app.tools.registry import ToolRegistry, create_registry

RESTART_PARAMS: dict[str, typing.Any] = {"container_name": "target_backend-api"}
GATE_MESSAGE = "without an approval gate"


@pytest.fixture
def mock_docker() -> AsyncMock:
    """Docker client that reports a successful restart if it is ever reached."""
    docker = AsyncMock()
    docker.restart_container.return_value = {
        "status": "restarted",
        "container_name": "target_backend-api",
    }
    return docker


@pytest.fixture
def registry(mock_docker: AsyncMock) -> ToolRegistry:
    """Registry backed by the mock Docker client."""
    return create_registry(mock_docker)


async def _new_incident(session: AsyncSession, registry: ToolRegistry) -> Orchestrator:
    """Create an orchestrator holding a fresh incident in RECEIVED."""
    orchestrator = Orchestrator(session, registry)
    await orchestrator.create_investigation("approval gate test", None)
    return orchestrator


@pytest.mark.anyio
async def test_write_tool_off_registry_is_blocked(
    registry: ToolRegistry, mock_docker: AsyncMock
) -> None:
    """Calling a write tool directly off the registry never reaches Docker."""
    tool = registry.get("restart_container")

    result = await tool.run(tool.spec.input_schema(**RESTART_PARAMS))

    assert result.success is False
    assert GATE_MESSAGE in (result.error or "")
    mock_docker.restart_container.assert_not_called()


@pytest.mark.anyio
async def test_authorizing_one_tool_does_not_authorize_another(
    registry: ToolRegistry, mock_docker: AsyncMock
) -> None:
    """The context guard is scoped to a single named tool."""
    tool = registry.get("restart_container")

    with authorized_write("docker_prune"):
        result = await tool.run(tool.spec.input_schema(**RESTART_PARAMS))

    assert result.success is False
    assert GATE_MESSAGE in (result.error or "")
    mock_docker.restart_container.assert_not_called()


def test_unauthorized_write_error_names_the_tool() -> None:
    """The error identifies which tool was blocked."""
    err = UnauthorizedWriteError("docker_prune")

    assert err.tool_name == "docker_prune"
    assert "docker_prune" in str(err)


@pytest.mark.anyio
async def test_executor_rejects_write_without_token(
    test_engine: AsyncEngine, registry: ToolRegistry, mock_docker: AsyncMock
) -> None:
    """Executor.execute_step refuses a write tool when no token is supplied."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = await _new_incident(session, registry)
        await session.commit()
        executor = Executor(registry, session)

        with pytest.raises(ApprovalRequiredError):
            await executor.execute_step(
                orchestrator.incident_id or "", "restart_container", RESTART_PARAMS
            )

    mock_docker.restart_container.assert_not_called()


@pytest.mark.anyio
async def test_executor_rejects_forged_token(
    test_engine: AsyncEngine, registry: ToolRegistry
) -> None:
    """A token with no approval record is rejected."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = await _new_incident(session, registry)
        await session.commit()
        executor = Executor(registry, session)

        with pytest.raises(ApprovalRequiredError, match="Unknown approval token"):
            await executor.execute_step(
                orchestrator.incident_id or "",
                "restart_container",
                RESTART_PARAMS,
                approval_token="apr_forged",
            )


@pytest.mark.anyio
async def test_planner_path_cannot_run_write_tool(
    test_engine: AsyncEngine, registry: ToolRegistry, mock_docker: AsyncMock
) -> None:
    """A write tool named during INVESTIGATING is refused (§1.3.2).

    This is the route a Planner-emitted step takes, and the one a crafted log
    line would try to steer.
    """
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = await _new_incident(session, registry)
        await orchestrator.start_investigation()
        await session.commit()

        with pytest.raises(ApprovalRequiredError):
            await orchestrator.run_tool("restart_container", RESTART_PARAMS)

    mock_docker.restart_container.assert_not_called()


@pytest.mark.anyio
async def test_approved_token_executes(
    test_engine: AsyncEngine, registry: ToolRegistry, mock_docker: AsyncMock
) -> None:
    """The happy path still works: an approved token executes the fix."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = await _new_incident(session, registry)
        await orchestrator.start_investigation()
        token = await orchestrator.propose_fix(
            "restart_container", RESTART_PARAMS, "one container", "test", "container is up"
        )
        await orchestrator.approve(token)
        await session.commit()

        result = await orchestrator.execute_fix(
            "restart_container", RESTART_PARAMS, approval_token=token
        )

        assert result.success is True

    mock_docker.restart_container.assert_awaited_once()


@pytest.mark.anyio
async def test_token_cannot_be_replayed(test_engine: AsyncEngine, registry: ToolRegistry) -> None:
    """A token that already executed a tool call cannot execute a second one."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = await _new_incident(session, registry)
        await orchestrator.start_investigation()
        token = await orchestrator.propose_fix(
            "restart_container", RESTART_PARAMS, "one container", "test", "container is up"
        )
        await orchestrator.approve(token)
        await orchestrator.execute_fix("restart_container", RESTART_PARAMS, approval_token=token)
        await session.commit()

        executor = Executor(registry, session)
        with pytest.raises(ApprovalRequiredError, match="already been used"):
            await executor.execute_step(
                orchestrator.incident_id or "",
                "restart_container",
                RESTART_PARAMS,
                approval_token=token,
            )


@pytest.mark.anyio
async def test_token_is_scoped_to_its_parameters(
    test_engine: AsyncEngine, registry: ToolRegistry, mock_docker: AsyncMock
) -> None:
    """Approving a restart of one container cannot restart another (§10.4)."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = await _new_incident(session, registry)
        await orchestrator.start_investigation()
        token = await orchestrator.propose_fix(
            "restart_container", RESTART_PARAMS, "one container", "test", "container is up"
        )
        await orchestrator.approve(token)
        await session.commit()

        executor = Executor(registry, session)
        with pytest.raises(ApprovalRequiredError, match="different"):
            await executor.execute_step(
                orchestrator.incident_id or "",
                "restart_container",
                {"container_name": "target_postgres"},
                approval_token=token,
            )

    mock_docker.restart_container.assert_not_called()


@pytest.mark.anyio
async def test_read_tools_need_no_approval(
    test_engine: AsyncEngine, registry: ToolRegistry
) -> None:
    """Read is free: read tools run autonomously with no token (§1.3.2)."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = await _new_incident(session, registry)
        await orchestrator.start_investigation()
        await session.commit()

        result = await orchestrator.run_tool("list_containers", {})

        assert result.success is True
