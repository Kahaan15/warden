"""Unit tests for PlannerAgent using PydanticAI TestModel."""

import pytest
from pydantic_ai.models.test import TestModel

from app.agents.planner.planner import PlannerAgent
from app.agents.planner.schemas import (
    Hypothesis,
    InvestigationPlan,
    PlannerResponse,
    ProposedFix,
    ToolStep,
)
from app.tools.registry import create_registry

# Drives agent internals directly (TestModel / real fallback paths).
pytestmark = pytest.mark.uses_agents


@pytest.fixture
def registry() -> object:
    from unittest.mock import MagicMock

    mock_docker_client = MagicMock()
    return create_registry(mock_docker_client)


@pytest.mark.anyio
async def test_create_initial_plan_returns_investigation(registry: object) -> None:
    from app.tools.registry import ToolRegistry

    assert isinstance(registry, ToolRegistry)

    # Initialize agent with test model
    planner = PlannerAgent(model="test", registry=registry)

    # Configure custom output for TestModel
    mock_plan = PlannerResponse(
        action="investigate",
        investigation_plan=InvestigationPlan(
            next_steps=[
                ToolStep(
                    tool_name="list_containers",
                    rationale="Check list of containers",
                )
            ],
            hypothesis=Hypothesis(summary="Initial check", confidence=0.1),
            reasoning="Checking system state.",
        ),
    )
    planner.agent.model = TestModel(custom_output_args=mock_plan)

    plan, messages = await planner.create_initial_plan("backend fails")
    assert plan.action == "investigate"
    assert plan.investigation_plan is not None
    assert plan.investigation_plan.next_steps[0].tool_name == "list_containers"
    assert len(messages) > 0


@pytest.mark.anyio
async def test_refine_with_observation_updates_hypothesis(registry: object) -> None:
    from app.tools.registry import ToolRegistry

    assert isinstance(registry, ToolRegistry)

    planner = PlannerAgent(model="test", registry=registry)

    mock_fix = PlannerResponse(
        action="propose_fix",
        proposed_fix=ProposedFix(
            tool_name="restart_container",
            params={"container_name": "target_backend"},
            blast_radius="restarts backend",
            rationale="container exited",
            expected_outcome="container running",
            hypothesis=Hypothesis(summary="oom crash", confidence=0.9),
        ),
    )
    planner.agent.model = TestModel(custom_output_args=mock_fix)

    # Refine the plan with an observation
    plan, _messages = await planner.refine(
        tool_name="list_containers",
        tool_call_id="tc_1",
        params={},
        result_data={"status": "exited", "ExitCode": 137},
        success=True,
        message_history=[],
    )

    assert plan.action == "propose_fix"
    assert plan.proposed_fix is not None
    assert plan.proposed_fix.tool_name == "restart_container"
    assert plan.proposed_fix.hypothesis.confidence == 0.9
