import typing

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import crud
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.registry import ToolRegistry


class OrchestratorInput(BaseModel):
    pass


class DummyRead(BaseTool):
    spec = ToolSpec(
        name="dummy_read",
        kind=ToolKind.READ,
        description="Dummy read tool.",
        input_schema=OrchestratorInput,
        requires_approval=False,
    )

    async def run_impl(self, params: typing.Any) -> dict[str, typing.Any]:
        return {"data": "read_ok"}


class DummyWrite(BaseTool):
    spec = ToolSpec(
        name="dummy_write",
        kind=ToolKind.WRITE,
        description="Dummy write tool.",
        input_schema=OrchestratorInput,
        requires_approval=True,
    )

    async def run_impl(self, params: typing.Any) -> dict[str, typing.Any]:
        return {"data": "write_ok"}


@pytest.fixture
def test_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(DummyRead())
    reg.register(DummyWrite())
    return reg


async def test_create_investigation(
    test_session: AsyncSession, test_registry: ToolRegistry
) -> None:
    """Orchestrator.create_investigation inserts row in RECEIVED state."""
    orchestrator = Orchestrator(test_session, test_registry)
    incident_id = await orchestrator.create_investigation("something is broken")

    assert incident_id is not None
    assert orchestrator.incident_id == incident_id
    assert orchestrator.current_state == IncidentState.RECEIVED

    # Verify db representation
    incident = await crud.get_incident(test_session, incident_id)
    assert incident is not None
    assert incident.state == "RECEIVED"
    assert incident.goal == "something is broken"


async def test_full_happy_path(
    test_session: AsyncSession, test_registry: ToolRegistry
) -> None:
    """Run an incident through the complete successful lifecycle."""
    orchestrator = Orchestrator(test_session, test_registry)
    await orchestrator.create_investigation("fix needed")

    # start_investigation
    await orchestrator.start_investigation()
    assert orchestrator.current_state == IncidentState.INVESTIGATING

    # run read tool
    result = await orchestrator.run_tool("dummy_read", {})
    assert result.success is True

    # propose fix
    token = await orchestrator.propose_fix(
        tool_name="dummy_write",
        params={},
        blast_radius="minor",
        rationale="requires restart",
    )
    assert orchestrator.current_state == IncidentState.AWAITING_APPROVAL  # type: ignore[comparison-overlap]

    # approve fix
    await orchestrator.approve(token)
    assert orchestrator.current_state == IncidentState.EXECUTING_FIX

    # execute write tool
    result_write = await orchestrator.execute_fix("dummy_write", {}, approval_token=token)
    assert result_write.success is True
    assert orchestrator.current_state == IncidentState.VERIFYING

    # verify passed
    await orchestrator.verify(passed=True, evidence=["checks passed"])
    assert orchestrator.current_state == IncidentState.RESOLVED


async def test_verification_failure_loops_back(
    test_session: AsyncSession, test_registry: ToolRegistry
) -> None:
    """If verification fails, state loops back to INVESTIGATING."""
    orchestrator = Orchestrator(test_session, test_registry)
    await orchestrator.create_investigation("faulty fix")
    await orchestrator.start_investigation()
    token = await orchestrator.propose_fix("dummy_write", {}, "minor", "test")
    await orchestrator.approve(token)
    await orchestrator.execute_fix("dummy_write", {}, approval_token=token)

    # verify failed
    await orchestrator.verify(passed=False, evidence=["checks failed"])
    assert orchestrator.current_state == IncidentState.INVESTIGATING


async def test_reject_closes_incident(
    test_session: AsyncSession, test_registry: ToolRegistry
) -> None:
    """If proposed action is rejected, state becomes CLOSED_NO_ACTION."""
    orchestrator = Orchestrator(test_session, test_registry)
    await orchestrator.create_investigation("rejection test")
    await orchestrator.start_investigation()
    token = await orchestrator.propose_fix("dummy_write", {}, "minor", "test")

    # reject
    await orchestrator.reject(token)
    assert orchestrator.current_state == IncidentState.CLOSED_NO_ACTION


async def test_escalate_from_investigating(
    test_session: AsyncSession, test_registry: ToolRegistry
) -> None:
    """Incident can transition from INVESTIGATING to ESCALATED directly."""
    orchestrator = Orchestrator(test_session, test_registry)
    await orchestrator.create_investigation("escalation test")
    await orchestrator.start_investigation()

    await orchestrator.escalate("Cannot solve problem")
    assert orchestrator.current_state == IncidentState.ESCALATED


async def test_resume_picks_up_state(
    test_session: AsyncSession, test_registry: ToolRegistry
) -> None:
    """Orchestrator can resume an active incident by ID, picking up its state."""
    # Create incident, transition to INVESTIGATING, commit
    init_orchestrator = Orchestrator(test_session, test_registry)
    incident_id = await init_orchestrator.create_investigation("resume test")
    await init_orchestrator.start_investigation()
    await test_session.commit()

    # Instantiate new orchestrator and resume
    new_orchestrator = Orchestrator(test_session, test_registry)
    resumed_state = await new_orchestrator.resume(incident_id)

    assert resumed_state == IncidentState.INVESTIGATING
    assert new_orchestrator.incident_id == incident_id
    assert new_orchestrator.current_state == IncidentState.INVESTIGATING


async def test_resume_nonexistent_raises(
    test_session: AsyncSession, test_registry: ToolRegistry
) -> None:
    """Resuming a nonexistent ID raises ValueError."""
    orchestrator = Orchestrator(test_session, test_registry)
    with pytest.raises(ValueError, match=r"Incident 'fake_id' not found\."):
        await orchestrator.resume("fake_id")


async def test_invalid_method_call_for_state(
    test_session: AsyncSession, test_registry: ToolRegistry
) -> None:
    """Calling transition functions out of order raises exception."""
    orchestrator = Orchestrator(test_session, test_registry)
    await orchestrator.create_investigation("out of order")

    # Can't approve a RECEIVED incident (must be AWAITING_APPROVAL)
    with pytest.raises(ValueError, match=r"Incident is not awaiting approval\."):
        await orchestrator.approve("apr_some_fake_token")
