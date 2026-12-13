"""Investigation-loop termination tests (§10.1, §17.2).

These pin a hang found by running the real pipeline against a live model. The
Planner returned a structurally valid response — ``action="investigate"`` with
no ``investigation_plan`` — which matched none of the loop's branches. The loop
therefore made no tool call, made no model call, and never incremented
``step_count``: it span at full speed, indefinitely, producing no log output.

That failure mode is worse than a crash. A crash is visible; this looked like a
slow investigation. The loop must terminate for *any* sequence of agent
responses, including malformed and adversarial ones.
"""

from __future__ import annotations

import asyncio
import typing
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agents.planner.schemas import (
    Hypothesis,
    InvestigationPlan,
    PlannerResponse,
    ToolStep,
)
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import TERMINAL_STATES, IncidentState
from app.tools.registry import create_registry


def _planner_returning(responses: list[PlannerResponse]) -> MagicMock:
    """Build a mock PlannerAgent that yields the given responses in order."""
    planner = MagicMock()
    remaining = list(responses)

    async def _next(*args: typing.Any, **kwargs: typing.Any) -> tuple[typing.Any, list[typing.Any]]:
        response = remaining.pop(0) if remaining else responses[-1]
        return response, []

    planner.create_initial_plan = _next
    planner.refine = _next
    planner.force_decision = _next
    return planner


@pytest.fixture
def registry() -> typing.Any:
    """Registry over a mock Docker client."""
    docker = AsyncMock()
    docker.list_containers.return_value = []
    return create_registry(docker)


EMPTY_INVESTIGATE = PlannerResponse(action="investigate", investigation_plan=None)


@pytest.mark.anyio
async def test_investigate_with_no_plan_does_not_hang(
    test_engine: AsyncEngine, registry: typing.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Planner that always returns an empty investigate turn still terminates.

    This is the exact response that caused the original unbounded spin.
    """
    monkeypatch.setattr(
        "app.orchestrator.orchestrator.PlannerAgent",
        lambda **kwargs: _planner_returning([EMPTY_INVESTIGATE]),
    )

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        state = await asyncio.wait_for(
            orchestrator.investigate(goal="backend is failing"), timeout=30
        )

        assert state in TERMINAL_STATES
        assert state is IncidentState.ESCALATED


@pytest.mark.anyio
async def test_empty_turn_then_recovery_still_completes(
    test_engine: AsyncEngine, registry: typing.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One malformed turn does not doom the investigation."""
    good = PlannerResponse(
        action="investigate",
        investigation_plan=InvestigationPlan(
            next_steps=[ToolStep(tool_name="list_containers", rationale="overview")],
            hypothesis=Hypothesis(summary="looking", confidence=0.2),
            reasoning="start broad",
        ),
    )
    escalate = PlannerResponse(action="escalate", escalation_reason="not enough evidence")
    monkeypatch.setattr(
        "app.orchestrator.orchestrator.PlannerAgent",
        lambda **kwargs: _planner_returning([EMPTY_INVESTIGATE, good, escalate]),
    )

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        state = await asyncio.wait_for(
            orchestrator.investigate(goal="backend is failing"), timeout=30
        )

        assert state in TERMINAL_STATES


@pytest.mark.anyio
async def test_endless_investigation_hits_the_step_limit(
    test_engine: AsyncEngine, registry: typing.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Planner that never commits is stopped by the step limit, not left running."""
    forever = PlannerResponse(
        action="investigate",
        investigation_plan=InvestigationPlan(
            next_steps=[ToolStep(tool_name="list_containers", rationale="again")],
            hypothesis=Hypothesis(summary="still looking", confidence=0.1),
            reasoning="keep going",
        ),
    )
    monkeypatch.setattr(
        "app.orchestrator.orchestrator.PlannerAgent",
        lambda **kwargs: _planner_returning([forever]),
    )

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        state = await asyncio.wait_for(
            orchestrator.investigate(goal="backend is failing"), timeout=60
        )

        assert state in TERMINAL_STATES


@pytest.mark.anyio
async def test_escalate_response_terminates_immediately(
    test_engine: AsyncEngine, registry: typing.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Escalation is a valid outcome and ends the loop at once (§12.2)."""
    monkeypatch.setattr(
        "app.orchestrator.orchestrator.PlannerAgent",
        lambda **kwargs: _planner_returning(
            [PlannerResponse(action="escalate", escalation_reason="low confidence")]
        ),
    )

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        state = await asyncio.wait_for(
            orchestrator.investigate(goal="backend is failing"), timeout=30
        )

        assert state is IncidentState.ESCALATED


@pytest.mark.anyio
async def test_propose_fix_without_a_fix_does_not_hang(
    test_engine: AsyncEngine, registry: typing.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """action='propose_fix' with no fix attached is unactionable, not a spin.

    Same class of defect as the empty investigate turn: the branch guard checks
    both the action *and* its payload, so a response that promises a fix without
    supplying one falls through every branch.
    """
    monkeypatch.setattr(
        "app.orchestrator.orchestrator.PlannerAgent",
        lambda **kwargs: _planner_returning(
            [PlannerResponse(action="propose_fix", proposed_fix=None)]
        ),
    )

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        state = await asyncio.wait_for(
            orchestrator.investigate(goal="backend is failing"), timeout=30
        )

        assert state is IncidentState.ESCALATED


@pytest.mark.anyio
async def test_alternating_unactionable_turns_still_terminate(
    test_engine: AsyncEngine, registry: typing.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mixed malformed turns cannot keep the loop alive indefinitely."""
    monkeypatch.setattr(
        "app.orchestrator.orchestrator.PlannerAgent",
        lambda **kwargs: _planner_returning(
            [
                PlannerResponse(action="investigate", investigation_plan=None),
                PlannerResponse(action="propose_fix", proposed_fix=None),
                PlannerResponse(action="investigate", investigation_plan=None),
                PlannerResponse(action="propose_fix", proposed_fix=None),
            ]
        ),
    )

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        state = await asyncio.wait_for(
            orchestrator.investigate(goal="backend is failing"), timeout=30
        )

        assert state in TERMINAL_STATES


@pytest.mark.anyio
async def test_agent_failure_escalates_instead_of_crashing(
    test_engine: AsyncEngine, registry: typing.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model that cannot produce usable output hands off, it does not crash.

    Found by running the live-model suite: strict parameter validation is
    correct, but when the model could not satisfy it, PydanticAI raised
    ``UnexpectedModelBehavior`` after exhausting its retries and the exception
    propagated straight out of ``investigate()``. The incident was left stranded
    in INVESTIGATING with no terminal state and no report.

    §12.2 makes ESCALATED first-class exactly so there is somewhere to go.
    """
    from pydantic_ai.exceptions import UnexpectedModelBehavior

    class _ExplodingPlanner:
        async def create_initial_plan(
            self, *args: typing.Any, **kwargs: typing.Any
        ) -> tuple[typing.Any, list[typing.Any]]:
            raise UnexpectedModelBehavior("Exceeded maximum output retries (5)")

    monkeypatch.setattr(
        "app.orchestrator.orchestrator.PlannerAgent", lambda **kwargs: _ExplodingPlanner()
    )

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        state = await asyncio.wait_for(
            orchestrator.investigate(goal="backend is failing"), timeout=30
        )

        assert state is IncidentState.ESCALATED


@pytest.mark.anyio
async def test_escalation_records_why_the_agent_failed(
    test_engine: AsyncEngine, registry: typing.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The escalation reason names the failure, so the handoff is actionable."""

    class _ExplodingPlanner:
        async def create_initial_plan(
            self, *args: typing.Any, **kwargs: typing.Any
        ) -> tuple[typing.Any, list[typing.Any]]:
            raise RuntimeError("provider unreachable")

    monkeypatch.setattr(
        "app.orchestrator.orchestrator.PlannerAgent", lambda **kwargs: _ExplodingPlanner()
    )

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)
        await orchestrator.investigate(goal="backend is failing")

        from app.db import crud

        transitions = list(await crud.get_state_history(session, orchestrator.incident_id or ""))

    escalation = [t for t in transitions if t.to_state == IncidentState.ESCALATED.value]
    assert escalation, "no escalation transition recorded"
    assert "provider unreachable" in (escalation[-1].reason or "")
