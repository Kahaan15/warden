"""Week 6 milestone verification — Verifier Agent and Loop-Back execution harness.

Demonstrates verification loop execution and the state machine loop-back
behavior (VERIFYING -> INVESTIGATING -> RESOLVED) when an initial fix fails.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.verifier.schemas import (
    VerificationOutcome,
    VerifierResponse,
)
from app.config import get_settings
from app.db.models import Base, StateTransition
from app.db.session import dispose_engine, init_engine
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry


async def run_harness() -> None:
    print("[INFO] Starting Week 6 approval + verification harness...")

    # 1. Initialize configuration and temporary database
    settings = get_settings()
    settings.db_path = settings.db_path.parent / f"week6_harness_{uuid.uuid4().hex[:8]}.db"

    engine = await init_engine(settings.db_path)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # 2. Create registry with mock Docker client
    mock_docker_client = AsyncMock()
    mock_docker_client.restart_container.return_value = {
        "status": "restarted",
        "container_name": "target_backend-api",
    }
    mock_docker_client.get_container_logs.return_value = {"logs": "Running on port 8000...\n"}
    mock_docker_client._validate_container_name = lambda name: None

    docker_client = DockerClientWrapper(
        base_url=settings.docker_base_url,
        managed_prefix="target_",
    )
    docker_client.client = mock_docker_client

    registry = create_registry(docker_client)

    # 3. Execute the full loop-back verification scenario
    async with AsyncSession(engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        # Step 1: Start investigation
        incident_id = await orchestrator.create_investigation(
            goal="backend is returning 502 Bad Gateway",
            context={"service": "backend-api"},
        )
        await orchestrator.start_investigation()

        assert orchestrator.current_state is not None
        print(f"[INFO] Incident created: {incident_id}. State: {orchestrator.current_state.value}")

        # Step 2: Propose the first (incorrect/insufficient) fix
        token1 = await orchestrator.propose_fix(
            tool_name="restart_container",
            params={"container_name": "target_nginx-proxy"},
            blast_radius="Proxy restart, brief routing blip.",
            rationale="Restart proxy to clear stale connections.",
            expected_outcome="Nginx logs confirm startup and backend API is reachable",
        )
        await session.commit()
        assert orchestrator.current_state is not None
        print(
            f"[INFO] First fix proposed. State: {orchestrator.current_state.value} "
            f"| Token: {token1}"
        )

        # Step 3: Approve and execute the first fix
        await orchestrator.approve(approval_token=token1)
        await session.commit()

        # Execute first fix (transitions to VERIFYING)
        await orchestrator.execute_fix(
            tool_name="restart_container",
            params_dict={"container_name": "target_nginx-proxy"},
            approval_token=token1,
        )
        await session.commit()
        assert orchestrator.current_state is not None
        print(f"[INFO] First fix executed. State: {orchestrator.current_state.value}")

        # Step 4: Run verification loop (mocking failure outcomes)
        mock_response_fail = VerifierResponse(
            action="complete",
            outcome=VerificationOutcome(
                passed=False,
                evidence=["Proxy restarted, but backend logs still report DB failure"],
                explanation=(
                    "Backend service remains unreachable because the database "
                    "connection has not recovered."
                ),
            ),
        )

        with patch("app.orchestrator.orchestrator.VerifierAgent") as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.start_verification = AsyncMock(
                return_value=(mock_response_fail, [])
            )
            MockAgent.return_value = mock_agent_instance

            print("[INFO] Running verification checks for first fix...")
            passed, _evidence, explanation = await orchestrator.run_verification_loop()
            await session.commit()

            print(f"[INFO] Verification passed: {passed}. Explanation: {explanation}")
            assert orchestrator.current_state is not None
            print(
                f"[INFO] State machine transitioned back to: "
                f"{orchestrator.current_state.value} (Loop-back)"
            )
            assert orchestrator.current_state.value == IncidentState.INVESTIGATING.value

        # Step 5: Propose the second (correct) fix
        token2 = await orchestrator.propose_fix(
            tool_name="restart_container",
            params={"container_name": "target_backend-api"},
            blast_radius="Restart backend container.",
            rationale="Re-establish DB pool resources on startup.",
            expected_outcome="backend-api container log matches clean startup logs",
        )
        await session.commit()
        assert orchestrator.current_state is not None
        print(
            f"[INFO] Second fix proposed. State: {orchestrator.current_state.value} "
            f"| Token: {token2}"
        )

        # Step 6: Approve and execute second fix
        await orchestrator.approve(approval_token=token2)
        await session.commit()

        await orchestrator.execute_fix(
            tool_name="restart_container",
            params_dict={"container_name": "target_backend-api"},
            approval_token=token2,
        )
        await session.commit()
        assert orchestrator.current_state is not None
        print(f"[INFO] Second fix executed. State: {orchestrator.current_state.value}")

        # Step 7: Run verification loop (mocking success outcomes)
        mock_response_success = VerifierResponse(
            action="complete",
            outcome=VerificationOutcome(
                passed=True,
                evidence=["backend-api container matches running pattern", "200 OK responded"],
                explanation="Database connection established, server healthy.",
            ),
        )

        with patch("app.orchestrator.orchestrator.VerifierAgent") as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.start_verification = AsyncMock(
                return_value=(mock_response_success, [])
            )
            MockAgent.return_value = mock_agent_instance

            print("[INFO] Running verification checks for second fix...")
            passed, _evidence, explanation = await orchestrator.run_verification_loop()
            await session.commit()

            print(f"[INFO] Verification passed: {passed}. Explanation: {explanation}")
            print(f"[INFO] State machine transitioned to: {orchestrator.current_state.value}")
            assert orchestrator.current_state.value == IncidentState.RESOLVED.value

    # 4. Dump transition audit trail to verify loop-back
    async with AsyncSession(engine) as session:
        transitions_stmt = (
            select(StateTransition)
            .where(StateTransition.incident_id == incident_id)
            .order_by(StateTransition.transitioned_at.asc())
        )
        transitions = (await session.execute(transitions_stmt)).scalars().all()

        print("\n[INFO] Complete state transition audit trail:")
        for t in transitions:
            print(f"  {t.from_state or 'START'} -> {t.to_state} | Reason: {t.reason}")

        # Assert the exact lifecycle, including the loop-back edge (§4.4).
        # Eleven states means ten transitions.
        expected = [
            "RECEIVED",
            "INVESTIGATING",
            "AWAITING_APPROVAL",
            "EXECUTING_FIX",
            "VERIFYING",
            "INVESTIGATING",  # loop-back: first fix did not resolve the incident
            "AWAITING_APPROVAL",
            "EXECUTING_FIX",
            "VERIFYING",
            "RESOLVED",
        ]
        actual = [t.to_state for t in transitions]
        assert actual == expected, f"unexpected lifecycle: {actual}"

    # 5. Cleanup database file
    await dispose_engine()
    # dispose_engine() only tears down the module-level engine; disposing the
    # local handle too releases aiosqlite's non-daemon worker threads, so the
    # script exits instead of printing SUCCESS and hanging.
    await engine.dispose()
    try:
        if settings.db_path.exists():
            settings.db_path.unlink()
    except Exception:
        pass

    print(
        "\n[SUCCESS] Week 6 milestone complete: "
        "verifier loops and state loop-backs validated successfully."
    )


if __name__ == "__main__":
    asyncio.run(run_harness())
