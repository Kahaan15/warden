"""Tool-spec safety limit tests (§10.1, §17.2).

``ToolSpec`` has always declared ``timeout_seconds`` and
``max_calls_per_incident``, and until now nothing read either. §10.1 calls the
second one "loop/runaway protection" and §17.2 lists it as the mitigation that
bounds a runaway tool loop regardless of what caused it. A declared limit that
is never enforced is worse than no limit, because it reads as protection.
"""

from __future__ import annotations

import asyncio
import typing
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.orchestrator.executor import Executor, ToolCallLimitExceededError
from app.orchestrator.orchestrator import Orchestrator
from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.registry import ToolRegistry, create_registry


class SlowToolInput(BaseModel):
    """No parameters; the tool simply sleeps."""


class SlowTool(BaseTool):
    """A read tool that always outlives its own timeout."""

    spec = ToolSpec(
        name="slow_tool",
        kind=ToolKind.READ,
        description="Sleeps longer than its declared timeout.",
        input_schema=SlowToolInput,
        requires_approval=False,
        timeout_seconds=1,
    )

    async def run_impl(self, params: SlowToolInput) -> dict[str, typing.Any]:
        """Sleep well past the declared timeout."""
        await asyncio.sleep(30)
        return {"never": "reached"}


@pytest.mark.anyio
async def test_tool_timeout_is_enforced() -> None:
    """A tool exceeding timeout_seconds fails fast instead of hanging."""
    tool = SlowTool()

    result = await asyncio.wait_for(tool.run(SlowToolInput()), timeout=10)

    assert result.success is False
    assert "timeout" in (result.error or "").lower()
    assert result.duration_ms < 10_000


@pytest.mark.anyio
async def test_timeout_reports_the_configured_limit() -> None:
    """The error names the limit that was exceeded, for debuggability."""
    tool = SlowTool()

    result = await asyncio.wait_for(tool.run(SlowToolInput()), timeout=10)

    assert "1s" in (result.error or "")


@pytest.mark.anyio
async def test_max_calls_per_incident_is_enforced(test_engine: AsyncEngine) -> None:
    """A tool cannot exceed its per-incident call budget (§10.1)."""
    docker = AsyncMock()
    docker.list_containers.return_value = []
    registry: ToolRegistry = create_registry(docker)

    tool = registry.get("list_containers")
    limit = 3
    tool.spec.max_calls_per_incident = limit

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)
        incident_id = await orchestrator.create_investigation("runaway loop", None)
        await session.commit()
        executor = Executor(registry, session)

        for _ in range(limit):
            await executor.execute_step(incident_id, "list_containers", {})
        await session.commit()

        with pytest.raises(ToolCallLimitExceededError) as excinfo:
            await executor.execute_step(incident_id, "list_containers", {})

        assert excinfo.value.limit == limit
        assert excinfo.value.tool_name == "list_containers"


@pytest.mark.anyio
async def test_call_budget_is_per_incident_not_global(test_engine: AsyncEngine) -> None:
    """Exhausting the budget on one incident does not block another."""
    docker = AsyncMock()
    docker.list_containers.return_value = []
    registry: ToolRegistry = create_registry(docker)
    registry.get("list_containers").spec.max_calls_per_incident = 2

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        first = Orchestrator(session, registry)
        first_id = await first.create_investigation("incident one", None)
        second = Orchestrator(session, registry)
        second_id = await second.create_investigation("incident two", None)
        await session.commit()

        executor = Executor(registry, session)
        for _ in range(2):
            await executor.execute_step(first_id, "list_containers", {})
        await session.commit()

        with pytest.raises(ToolCallLimitExceededError):
            await executor.execute_step(first_id, "list_containers", {})

        # The second incident still has its full budget.
        result = await executor.execute_step(second_id, "list_containers", {})
        assert result.success is True
