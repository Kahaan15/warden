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

    # A tool whose parameters are all optional accepts the default empty dict
    step_defaults = ToolStep(
        tool_name="list_containers",
        rationale="Overview of container health",
    )
    assert step_defaults.params == {}


def test_tool_step_rejects_missing_required_params() -> None:
    """A step omitting a required tool parameter fails agent-output validation.

    Small local models routinely emit ``params: {}``. Catching it here means
    PydanticAI retries with the validation error instead of the Executor
    rejecting the call after the investigation step has already been spent.
    """
    with pytest.raises(ValidationError):
        ToolStep(tool_name="get_container_logs", rationale="Get logs")

    with pytest.raises(ValidationError):
        ToolStep(tool_name="check_dependency_health", rationale="Probe dependency")


def test_tool_step_rejects_unknown_tool_name() -> None:
    """Tool names outside the registry read-tool allowlist are rejected (§10.2)."""
    with pytest.raises(ValidationError):
        ToolStep(tool_name="monitoring_tool_1", rationale="Hallucinated tool")

    # A write tool may never appear in an investigation step (§1.3.2)
    with pytest.raises(ValidationError):
        ToolStep(tool_name="restart_container", rationale="Not allowed while investigating")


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
        next_steps=[ToolStep(tool_name="list_containers", rationale="check health")],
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


def test_param_validation_error_tells_the_model_what_to_send() -> None:
    """The retry message names the required fields, not just the violation.

    A live run showed a 7B model failing to self-correct across five retries
    against a bare Pydantic error. The message is a prompt, so it has to be
    actionable.
    """
    from app.tools.schemas import validate_tool_params

    with pytest.raises(ValueError) as excinfo:
        validate_tool_params("restart_container", {"container": "target_backend-api"})

    message = str(excinfo.value)
    assert "Required fields" in message
    assert "container_name" in message
    assert "Accepted fields" in message


def test_param_validation_accepts_all_optional_tools() -> None:
    """A tool with no required fields accepts an empty object."""
    from app.tools.schemas import validate_tool_params

    validate_tool_params("list_containers", {})
    validate_tool_params("get_disk_usage", {})


@pytest.mark.parametrize(
    "summary",
    [
        # Both from a live run in which the model named the fix as its final diagnosis.
        "Restarting the 'target_postgres' container will resolve the backend issue.",
        "Restarting the container will resolve the issue by using the correct codebase.",
    ],
)
def test_hypothesis_must_state_a_cause_not_a_fix(summary: str) -> None:
    """A remedy is rejected, so the model is asked again for the cause."""
    with pytest.raises(ValidationError, match="root cause"):
        Hypothesis(summary=summary, confidence=0.9)


def test_hypothesis_may_mention_restarts_as_a_symptom() -> None:
    """Only describing the remedy is refused."""
    assert Hypothesis(summary="target_worker keeps restarting: exit code 1", confidence=0.9)


def test_cause_is_written_before_the_action() -> None:
    """Models fill fields in schema order, so the cause must not come last."""
    assert next(iter(ProposedFix.model_fields)) == "hypothesis"
    assert list(InvestigationPlan.model_fields) == ["reasoning", "hypothesis", "next_steps"]
