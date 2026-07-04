"""Unit tests for Planner Agent Pydantic schemas."""

import pytest
from pydantic import ValidationError

from app.agents.planner.schemas import (
    Hypothesis,
    InvestigationPlan,
    PlannerResponse,
    ProposedFix,
    ToolStep,
)


def test_tool_step_validation() -> None:
    # Valid model
    step = ToolStep(
        tool_name="list_containers",
        params={"status_filter": "running"},
        rationale="Check running containers",
    )
    assert step.tool_name == "list_containers"
    assert step.params == {"status_filter": "running"}

    # Rejects empty tool_name if validation rules are added, but standard ToolStep takes any string
    # Let's ensure default dict factory works
    step_defaults = ToolStep(
        tool_name="get_container_logs",
        rationale="Get logs",
    )
    assert step_defaults.params == {}


def test_hypothesis_confidence_bounds() -> None:
    # Valid bounds
    h = Hypothesis(summary="test", confidence=0.5)
    assert h.confidence == 0.5

    # Rejects out of bounds
    with pytest.raises(ValidationError):
        Hypothesis(summary="test", confidence=-0.1)

    with pytest.raises(ValidationError):
        Hypothesis(summary="test", confidence=1.1)


def test_planner_response_investigate_schema() -> None:
    # Valid investigation response
    plan = InvestigationPlan(
        next_steps=[
            ToolStep(tool_name="list_containers", rationale="check health")
        ],
        hypothesis=Hypothesis(summary="Initial check", confidence=0.2),
        reasoning="Starting out",
    )
    resp = PlannerResponse(
        action="investigate",
        investigation_plan=plan,
    )
    assert resp.action == "investigate"
    assert resp.investigation_plan is not None


def test_proposed_fix_validation() -> None:
    # Valid ProposedFix
    fix = ProposedFix(
        tool_name="restart_container",
        params={"container_name": "target_backend"},
        blast_radius="restarts backend container",
        rationale="container down",
        expected_outcome="container running",
        hypothesis=Hypothesis(summary="oom", confidence=0.9),
    )
    assert fix.tool_name == "restart_container"
    assert fix.expected_outcome == "container running"
