"""Week 7 milestone verification — Reporter Agent and Memory Precedent execution harness.

Demonstrates incident reporting and precedent retrieval context integration in action.
"""

import asyncio
import typing
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.planner.schemas import PlannerResponse
from app.agents.reporter.schemas import ReporterResponse, ReporterSummary
from app.agents.verifier.schemas import VerificationOutcome, VerifierResponse
from app.config import get_settings
from app.db.models import Base
from app.db.session import dispose_engine, init_engine
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry


async def run_harness() -> None:
    print("[INFO] Starting Week 7 reporter + memory harness...")

    # 1. Initialize configuration and temporary database
    settings = get_settings()
    settings.db_path = settings.db_path.parent / f"week7_harness_{uuid.uuid4().hex[:8]}.db"

    engine = await init_engine(settings.db_path)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # 2. Create registry with mock Docker client
    mock_docker = AsyncMock()
    mock_docker.restart_container.return_value = {
        "status": "restarted",
        "container_name": "target_postgres",
    }
    mock_docker._validate_container_name = lambda name: None

    docker_client = DockerClientWrapper(
        base_url=settings.docker_base_url,
        managed_prefix="target_",
    )
    docker_client.client = mock_docker
    registry = create_registry(docker_client)

    # We will patch embed_text to return similar deterministic vectors
    # for the two incidents to guarantee precedent similarity.
    def mock_embed(text: str, settings_arg: typing.Any) -> list[float]:
        if "Postgres OOM" in text:
            return [1.0] + [0.0] * 127
        else:
            return [0.95] + [0.05] + [0.0] * 126

    # 3. Simulate Incident 1
    print("[INFO] Phase 1: Resolving Incident 1 (Postgres shared memory limit)...")
    async with AsyncSession(engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        # Mock PlannerAgent responses
        mock_planner_resp = MagicMock()
        mock_planner_resp.output = PlannerResponse(
            action="propose_fix",
            proposed_fix={
                "tool_name": "restart_container",
                "params": {"container_name": "target_postgres"},
                "blast_radius": "minor restart downtime",
                "rationale": "Postgres container crashed due to memory constraints",
                "expected_outcome": "Postgres database matches clean logs and accepts connections",
                "hypothesis": {
                    "summary": "Postgres shared memory limit crash",
                    "confidence": 0.85,
                    "supporting_evidence": [],
                    "contradicting_evidence": [],
                },
            },
        )
        mock_planner_resp.all_messages = lambda: []

        # Mock VerifierAgent responses.
        # Agent.run returns a result object whose .output carries the response,
        # so the mock must be wrapped the same way the planner/reporter mocks are.
        mock_verifier_resp = MagicMock()
        mock_verifier_resp.output = VerifierResponse(
            action="complete",
            outcome=VerificationOutcome(
                passed=True,
                evidence=["database connection successful"],
                explanation="Postgres service recovered",
            ),
        )
        mock_verifier_resp.all_messages = lambda: []

        # Mock ReporterAgent responses
        mock_reporter_resp = MagicMock()
        mock_reporter_resp.output = ReporterResponse(
            markdown="# SRE Postmortem - Postgres Outage\nResolved shared memory limit.",
            json_summary=ReporterSummary(
                incident_id="inc_dummy_1",
                goal="Postgres OOM crash because of shared memory limits",
                final_state="RESOLVED",
                root_cause="Postgres container crashed due to shared memory limits",
                fix_applied="restart_container",
                verification_passed=True,
                evidence_citations=[],
                duration_ms=2500,
            ),
        )

        patch_run = patch(
            "pydantic_ai.Agent.run",
            side_effect=[mock_planner_resp, mock_verifier_resp, mock_reporter_resp],
        )
        patch_embed = patch("app.memory.retrieval.embed_text", side_effect=mock_embed)

        with patch_run, patch_embed:
            # Investigate triggers the plan, we get proposed fix
            state = await orchestrator.investigate(
                goal="Postgres OOM crash because of shared memory limits"
            )
            assert state == IncidentState.AWAITING_APPROVAL
            print(f"[INFO] Incident 1 proposed fix. State: {state.value}")

            # Fetch pending approval token and approve
            from app.db import crud

            inc_id = orchestrator.incident_id
            assert inc_id is not None

            approval_rec = await crud.get_pending_approval(session, inc_id)
            assert approval_rec is not None
            token = approval_rec.token

            await orchestrator.approve(token)
            curr_state = orchestrator.current_state
            assert curr_state is not None
            curr_state_val = curr_state.value
            print(f"[INFO] Incident 1 approved. State: {curr_state_val}")

            # Execute fix
            await orchestrator.execute_fix(
                tool_name="restart_container",
                params_dict={"container_name": "target_postgres"},
                approval_token=token,
            )
            print(f"[INFO] Incident 1 fix executed. State: {curr_state_val}")

            # Run verifier loop (transitions to RESOLVED, runs reporter and saves memory)
            passed, _, _ = await orchestrator.run_verification_loop()
            await session.commit()
            print(f"[INFO] Incident 1 verification: {passed}. State: {curr_state_val}")

            # Check that report exists in database
            report = await crud.get_report(session, inc_id)
            assert report is not None
            print("[INFO] Incident 1 report stored successfully in database.")

            # Check memory exists
            memories = await crud.get_all_memories(session)
            assert len(memories) == 1
            print("[INFO] Incident 1 memory stored successfully in database.")

    # 4. Simulate Incident 2 (Similar goal)
    print("\n[INFO] Phase 2: Starting Incident 2 (database container failed)...")
    async with AsyncSession(engine, expire_on_commit=False) as session:
        orchestrator2 = Orchestrator(session, registry)

        # Mock Planner to inspect memory context
        async def mock_initial_plan(
            goal: str,
            context: dict[str, typing.Any] | None = None,
            memory_context: str | None = None,
        ) -> tuple[typing.Any, list[typing.Any]]:
            assert memory_context is not None
            print(f"[INFO] Incident 2 Planner received Memory Context:\n{memory_context}")
            assert "Postgres OOM crash" in memory_context
            # raw markdown is hidden, summary is shown
            assert "resolved_shared_memory" not in memory_context
            print("[SUCCESS] Planner successfully consumed precedent incident context!")

            # Return dummyResponse to stop loop
            from app.agents.planner.schemas import PlannerResponse

            resp = PlannerResponse(
                action="escalate",
                escalation_reason="Found precedent, manual handoff test",
            )
            return resp, []

        patch_plan = patch(
            "app.agents.planner.planner.PlannerAgent.create_initial_plan",
            side_effect=mock_initial_plan,
        )
        patch_emb = patch("app.memory.retrieval.embed_text", side_effect=mock_embed)

        with patch_plan, patch_emb:
            # investigate should automatically query memories matching Inc 1
            await orchestrator2.investigate(
                goal="database container failed due to memory constraints"
            )

    await dispose_engine()
    # dispose_engine() only tears down the module-level engine; disposing the
    # local handle too releases aiosqlite's non-daemon worker threads, so the
    # script exits instead of printing SUCCESS and hanging.
    await engine.dispose()
    success_msg = (
        "\n[SUCCESS] Week 7 milestone complete: "
        "SRE report and memory system validated successfully."
    )
    print(success_msg)


if __name__ == "__main__":
    asyncio.run(run_harness())
