import typing

import pytest
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import crud
from app.db.models import ToolCall
from app.orchestrator.executor import Executor
from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.registry import ToolNotFoundError, ToolRegistry


class ExecutorDummyInput(BaseModel):
    """Input parameters for the dummy test tool."""

    param_str: str = Field(..., min_length=3)
    param_int: int = Field(default=42)


class DummyTool(BaseTool):
    """A minimal mock tool for testing Executor behavior."""

    spec = ToolSpec(
        name="dummy_tool",
        kind=ToolKind.READ,
        description="A dummy test tool.",
        input_schema=ExecutorDummyInput,
        requires_approval=False,
    )

    async def run_impl(self, params: ExecutorDummyInput) -> dict[str, typing.Any]:
        return {
            "echo_str": params.param_str,
            "echo_int": params.param_int,
            "executed": True,
        }


@pytest.fixture
def registry() -> ToolRegistry:
    """Fixture supplying a registry with our DummyTool registered."""
    reg = ToolRegistry()
    reg.register(DummyTool())
    return reg


async def test_execute_step_valid_tool(
    test_session: AsyncSession, registry: ToolRegistry
) -> None:
    """Run a valid tool via Executor, assert ToolResult and DB audit row logic."""
    incident = await crud.create_incident(test_session, "test execute goal")
    executor = Executor(registry, test_session)

    params = {"param_str": "hello", "param_int": 10}

    # Run step
    result = await executor.execute_step(incident.id, "dummy_tool", params)

    assert result.success is True
    assert result.data.get("echo_str") == "hello"
    assert result.data.get("echo_int") == 10
    assert result.data.get("executed") is True
    assert "tool_call_id" in result.data
    assert result.error is None
    assert result.duration_ms >= 0

    # Query DB to check if ToolCall audit row was created (§13.2)
    stmt = select(ToolCall).where(ToolCall.incident_id == incident.id)
    db_result = await test_session.execute(stmt)
    tool_calls = db_result.scalars().all()

    assert len(tool_calls) == 1
    call = tool_calls[0]
    assert call.tool_name == "dummy_tool"
    assert call.kind == "read"
    import json
    assert json.loads(call.params_json) == {"param_str": "hello", "param_int": 10}
    assert call.result_json is not None
    assert json.loads(call.result_json) == {"echo_str": "hello", "echo_int": 10, "executed": True}
    assert call.success == 1
    assert call.duration_ms == result.duration_ms
    assert call.started_at is not None


async def test_execute_step_unknown_tool_raises(
    test_session: AsyncSession, registry: ToolRegistry
) -> None:
    """Invoking an unregistered tool name must raise ToolNotFoundError."""
    incident = await crud.create_incident(test_session, "test unknown tool")
    executor = Executor(registry, test_session)

    with pytest.raises(ToolNotFoundError, match="is not registered in the allowlist"):
        await executor.execute_step(incident.id, "unknown_tool", {})


async def test_execute_step_bad_params_raises(
    test_session: AsyncSession, registry: ToolRegistry
) -> None:
    """Invoking a tool with parameters failing schema validation raises ValidationError."""
    incident = await crud.create_incident(test_session, "test bad params")
    executor = Executor(registry, test_session)

    # param_str has min_length=3, "hi" will fail
    bad_params = {"param_str": "hi"}

    with pytest.raises(ValidationError):
        await executor.execute_step(incident.id, "dummy_tool", bad_params)


async def test_audit_row_captures_duration(
    test_session: AsyncSession, registry: ToolRegistry
) -> None:
    """Verify that duration metrics match between in-memory result and DB record."""
    incident = await crud.create_incident(test_session, "test duration match")
    executor = Executor(registry, test_session)

    result = await executor.execute_step(
        incident.id, "dummy_tool", {"param_str": "testing_duration"}
    )

    stmt = select(ToolCall).where(ToolCall.incident_id == incident.id)
    db_result = await test_session.execute(stmt)
    call = db_result.scalar_one()

    assert call.duration_ms == result.duration_ms
