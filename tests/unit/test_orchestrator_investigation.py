"""Unit tests for Orchestrator investigation loop."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.planner.planner import PlannerAgent
from app.agents.planner.schemas import (
    Hypothesis,
    InvestigationPlan,
    PlannerResponse,
    ProposedFix,
    ToolStep,
)
from app.db import crud
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.base import ToolResult
from app.tools.registry import create_registry


@pytest.fixture
def registry() -> object:
    mock_docker_client = MagicMock()
    return create_registry(mock_docker_client)


@pytest.mark.anyio
async def test_investigate_happy_path(test_session: AsyncSession, registry: object) -> None:
    from app.tools.registry import ToolRegistry

    assert isinstance(registry, ToolRegistry)

    orchestrator = Orchestrator(test_session, registry)

    # 1. Create a mocked planner
    mock_planner = MagicMock(spec=PlannerAgent)

    # First Planner turn: run list_containers
    mock_plan_response = PlannerResponse(
        action="investigate",
        investigation_plan=InvestigationPlan(
            next_steps=[
                ToolStep(
                    tool_name="list_containers",
                    params={},
                    rationale="Check health",
                )
            ],
            hypothesis=Hypothesis(
                summary="Initial triage",
                confidence=0.2,
                supporting_evidence=[],
                contradicting_evidence=[],
            ),
            reasoning="Starting triage.",
        ),
    )
    mock_planner.create_initial_plan = AsyncMock(return_value=(mock_plan_response, []))

    # Second Planner turn: propose fix
    mock_fix_response = PlannerResponse(
        action="propose_fix",
        proposed_fix=ProposedFix(
            tool_name="restart_container",
            params={"container_name": "target_backend-api"},
            blast_radius="restarts backend",
            rationale="oom",
            expected_outcome="healthy backend",
            hypothesis=Hypothesis(
                summary="oom crash confirmed",
                confidence=0.8,
                supporting_evidence=["tc_1"],
                contradicting_evidence=[],
            ),
        ),
    )
    mock_planner.refine = AsyncMock(return_value=(mock_fix_response, []))

    # Mock tool executor behavior in tests. The Executor stamps the audit row's
    # ID onto every result, and the Orchestrator cites it back to the Planner.
    mock_run_tool = AsyncMock(
        return_value=ToolResult(success=True, data={"tool_call_id": "tc_1"}, duration_ms=1)
    )

    # Run the investigation loop with patched PlannerAgent constructor
    with (
        patch("app.orchestrator.orchestrator.PlannerAgent", return_value=mock_planner),
        patch.object(orchestrator, "run_tool", mock_run_tool),
    ):
        final_state = await orchestrator.investigate("my backend crashed")

    assert final_state == IncidentState.AWAITING_APPROVAL
    assert orchestrator.incident_id is not None

    # Check DB transitions
    transitions = await crud.get_state_history(test_session, orchestrator.incident_id)
    assert len(transitions) >= 3  # RECEIVED -> INVESTIGATING -> AWAITING_APPROVAL

    # Check DB hypotheses
    hypotheses = await crud.get_hypothesis_history(test_session, orchestrator.incident_id)
    assert len(hypotheses) == 2
    assert hypotheses[0].summary == "Initial triage"
    assert hypotheses[1].summary == "oom crash confirmed"


@pytest.mark.anyio
async def test_investigate_escalates_on_low_confidence(
    test_session: AsyncSession, registry: object
) -> None:
    from app.tools.registry import ToolRegistry

    assert isinstance(registry, ToolRegistry)

    orchestrator = Orchestrator(test_session, registry)

    mock_planner = MagicMock(spec=PlannerAgent)

    # First turn: escalate immediately
    mock_escalate_response = PlannerResponse(
        action="escalate",
        escalation_reason="Plan exhausted with no clear cause.",
    )
    mock_planner.create_initial_plan = AsyncMock(return_value=(mock_escalate_response, []))

    with patch("app.orchestrator.orchestrator.PlannerAgent", return_value=mock_planner):
        final_state = await orchestrator.investigate("some vague problem")

    assert final_state == IncidentState.ESCALATED
    assert orchestrator.incident_id is not None

    # Verify escalation logged in transition history
    transitions = await crud.get_state_history(test_session, orchestrator.incident_id)
    assert transitions[-1].to_state == "ESCALATED"
    assert transitions[-1].reason is not None
    assert "Plan exhausted with no clear cause" in transitions[-1].reason
