"""Unit tests for the Orchestrator's automated verifier agent loop."""

import json
import typing
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agents.verifier.schemas import (
    VerificationOutcome,
    VerifierResponse,
)
from app.db.models import Approval, Incident
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.registry import ToolRegistry


class VerifierDummyInput(BaseModel):
    pass


class DummyRead(BaseTool):
    spec = ToolSpec(
        name="dummy_read",
        kind=ToolKind.READ,
        description="Dummy read tool.",
        input_schema=VerifierDummyInput,
        requires_approval=False,
    )

    async def run_impl(self, params: typing.Any) -> dict[str, typing.Any]:
        return {"logs": "service running normally"}


class DummyWrite(BaseTool):
    spec = ToolSpec(
        name="dummy_write",
        kind=ToolKind.WRITE,
        description="Dummy write tool.",
        input_schema=VerifierDummyInput,
        requires_approval=True,
    )

    async def run_impl(self, params: typing.Any) -> dict[str, typing.Any]:
        return {"status": "restarted"}


@pytest.fixture
def test_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(DummyRead())
    reg.register(DummyWrite())
    return reg


@pytest.fixture
async def setup_incident(test_engine: AsyncEngine) -> str:
    """Setup a test incident in the database, transitioning it to VERIFYING."""
    incident_id = "inc_test_verification_loop"
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        incident = Incident(
            id=incident_id,
            goal="Backend is returning 500 errors",
            context_json=None,
            state="VERIFYING",
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
        )
        session.add(incident)
        await session.flush()

        # Add approval record with expected outcome
        approval = Approval(
            token="apr_test_verification",
            incident_id=incident_id,
            tool_name="dummy_write",
            params_hash="dummy_hash",
            params_json=json.dumps({}),
            decision="approved",
            expected_outcome="dummy_read returns healthy logs",
            issued_at=datetime.now(UTC).isoformat(),
            expires_at=(datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
            decided_at=datetime.now(UTC).isoformat(),
        )
        session.add(approval)
        await session.commit()
    return incident_id


@pytest.mark.anyio
async def test_verification_success_resolves(
    test_engine: AsyncEngine,
    setup_incident: str,
    test_registry: ToolRegistry,
) -> None:
    """Verification success transitions the incident to RESOLVED state."""
    incident_id = setup_incident

    async with AsyncSession(test_engine) as session:
        orchestrator = Orchestrator(session, test_registry)
        await orchestrator.resume(incident_id)

        # Mock VerifierAgent response to immediately succeed
        mock_response = VerifierResponse(
            action="complete",
            outcome=VerificationOutcome(
                passed=True,
                evidence=["dummy_read logs confirm success"],
                explanation="System has fully recovered.",
            ),
        )

        with patch("app.agents.verifier.verifier.VerifierAgent") as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.start_verification = AsyncMock(
                return_value=(mock_response, [])
            )
            MockAgent.return_value = mock_agent_instance

            passed, evidence, _explanation = await orchestrator.run_verification_loop()
            await session.commit()

            assert passed is True
            assert orchestrator.current_state == IncidentState.RESOLVED
            assert "logs confirm success" in evidence[0]


@pytest.mark.anyio
async def test_verification_failure_loops_back(
    test_engine: AsyncEngine,
    setup_incident: str,
    test_registry: ToolRegistry,
) -> None:
    """Verification failure transitions the incident state back to INVESTIGATING."""
    incident_id = setup_incident

    async with AsyncSession(test_engine) as session:
        orchestrator = Orchestrator(session, test_registry)
        await orchestrator.resume(incident_id)

        # Mock VerifierAgent response to fail
        mock_response = VerifierResponse(
            action="complete",
            outcome=VerificationOutcome(
                passed=False,
                evidence=["dummy_read still reports errors"],
                explanation="System has NOT recovered.",
            ),
        )

        with patch("app.agents.verifier.verifier.VerifierAgent") as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.start_verification = AsyncMock(
                return_value=(mock_response, [])
            )
            MockAgent.return_value = mock_agent_instance

            passed, _evidence, _explanation = await orchestrator.run_verification_loop()
            await session.commit()

            assert passed is False
            assert orchestrator.current_state == IncidentState.INVESTIGATING
            assert orchestrator.verification_attempts == 1


@pytest.mark.anyio
async def test_verification_attempts_limit_escalates(
    test_engine: AsyncEngine,
    setup_incident: str,
    test_registry: ToolRegistry,
) -> None:
    """Reaching maximum verification loop attempts escalates the incident state."""
    incident_id = setup_incident

    async with AsyncSession(test_engine) as session:
        orchestrator = Orchestrator(session, test_registry)
        await orchestrator.resume(incident_id)

        # Set verification attempts to the limit
        orchestrator.verification_attempts = 2

        # Mock VerifierAgent response to fail again
        mock_response = VerifierResponse(
            action="complete",
            outcome=VerificationOutcome(
                passed=False,
                evidence=["third failure check"],
                explanation="Repeatedly failing verification checks.",
            ),
        )

        with patch("app.agents.verifier.verifier.VerifierAgent") as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.start_verification = AsyncMock(
                return_value=(mock_response, [])
            )
            MockAgent.return_value = mock_agent_instance

            passed, _evidence, _explanation = await orchestrator.run_verification_loop()
            await session.commit()

            assert passed is False
            assert orchestrator.current_state == IncidentState.ESCALATED
            assert orchestrator.verification_attempts == 3
