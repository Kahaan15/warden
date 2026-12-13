"""Unit tests for VerifierAgent using PydanticAI TestModel."""

import pytest
from pydantic_ai.models.test import TestModel

from app.agents.verifier.schemas import (
    VerificationOutcome,
    VerificationStep,
    VerifierResponse,
)
from app.agents.verifier.verifier import VerifierAgent
from app.tools.registry import create_registry

# Drives agent internals directly (TestModel / real fallback paths).
pytestmark = pytest.mark.uses_agents


@pytest.fixture
def registry() -> object:
    from unittest.mock import MagicMock

    mock_docker_client = MagicMock()
    return create_registry(mock_docker_client)


@pytest.mark.anyio
async def test_verifier_registry_filtering(registry: object) -> None:
    from app.tools.registry import ToolRegistry

    assert isinstance(registry, ToolRegistry)

    # Initialize verifier agent
    verifier = VerifierAgent(model="test", registry=registry)

    # Verify that write tools are not listed in descriptions/prompts
    tool_desc = verifier._build_tool_descriptions()
    assert "list_containers" in tool_desc
    assert "get_container_logs" in tool_desc
    assert "restart_container" not in tool_desc
    assert "docker_prune" not in tool_desc


@pytest.mark.anyio
async def test_start_verification_diagnostics(registry: object) -> None:
    from app.tools.registry import ToolRegistry

    assert isinstance(registry, ToolRegistry)

    verifier = VerifierAgent(model="test", registry=registry)

    # Configure custom output for TestModel to request diagnostic steps
    mock_response = VerifierResponse(
        action="investigate",
        next_steps=[
            VerificationStep(
                tool_name="get_container_logs",
                params={"container_name": "target_backend", "tail_lines": 20},
                rationale="Checking backend logs for startup errors",
            )
        ],
    )
    verifier.agent.model = TestModel(custom_output_args=mock_response)

    plan, _messages = await verifier.start_verification(
        goal="backend fails",
        tool_name="restart_container",
        params={"container_name": "target_backend"},
        expected_outcome="target_backend is running and healthy",
    )

    assert plan.action == "investigate"
    assert len(plan.next_steps) == 1
    assert plan.next_steps[0].tool_name == "get_container_logs"
    assert plan.next_steps[0].params["container_name"] == "target_backend"


@pytest.mark.anyio
async def test_refine_verification_outcome_success(registry: object) -> None:
    from app.tools.registry import ToolRegistry

    assert isinstance(registry, ToolRegistry)

    verifier = VerifierAgent(model="test", registry=registry)

    # Configure custom output to mark verification as complete and passed
    mock_response = VerifierResponse(
        action="complete",
        outcome=VerificationOutcome(
            passed=True,
            evidence=["target_backend is running", "HTTP ping 200 OK"],
            explanation="Logs confirm clean startup and ping reports healthy status.",
        ),
    )
    verifier.agent.model = TestModel(custom_output_args=mock_response)

    # Setup a dummy message history
    history: list[object] = []

    plan, _messages = await verifier.refine_verification(
        tool_name="get_container_logs",
        tool_call_id="tc_test_1",
        params={"container_name": "target_backend"},
        result_data={"logs": "Starting backend API...\nRunning on port 8000...\n"},
        success=True,
        message_history=history,
    )

    assert plan.action == "complete"
    assert plan.outcome is not None
    assert plan.outcome.passed is True
    assert len(plan.outcome.evidence) == 2
    assert "ping" in plan.outcome.explanation
