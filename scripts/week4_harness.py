"""Week 4 milestone verification — autonomous SRE investigation harness.

Simulates a complete investigation loop using a mocked Planner agent
and mocked Docker client tools to verify the state transitions, hypothesis
logging, and loop coordination work perfectly in SQLite.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.planner.schemas import (
    Hypothesis,
    InvestigationPlan,
    PlannerResponse,
    ProposedFix,
    ToolStep,
)
from app.config import get_settings
from app.db import crud
from app.db.session import dispose_engine, init_engine
from app.orchestrator.orchestrator import Orchestrator
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry


async def run_harness() -> None:
    # 1. Initialize DB and configuration
    settings = get_settings()
    # Use a unique temporary SQLite database for the harness run
    import uuid

    settings.db_path = settings.db_path.parent / f"week4_harness_{uuid.uuid4().hex[:8]}.db"

    # Run migrations/create tables
    from app.db.models import Base

    engine = await init_engine(settings.db_path)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # 2. Create tools and registry with mock Docker client
    mock_docker_client = AsyncMock()
    mock_docker_client._validate_container_name = lambda name: None
    mock_docker_client.list_containers.return_value = [
        {
            "Name": "/target_backend-api",
            "State": {"Status": "exited", "ExitCode": 137},
        }
    ]

    docker_client = DockerClientWrapper(
        base_url=settings.docker_base_url,
        managed_prefix="target_",
    )
    docker_client.client = mock_docker_client

    registry = create_registry(docker_client)

    # 3. Instantiate session and Orchestrator
    async with AsyncSession(engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        # 4. Mock the PlannerAgent class inside the orchestrator's investigate call
        # Let's mock create_initial_plan and refine to return mock responses.
        from app.agents.planner.planner import PlannerAgent

        mock_planner = MagicMock(spec=PlannerAgent)

        # First turn: investigate and run list_containers
        mock_plan_response = PlannerResponse(
            action="investigate",
            investigation_plan=InvestigationPlan(
                next_steps=[
                    ToolStep(
                        tool_name="list_containers",
                        params={},
                        rationale="Check container health and find exited containers",
                    )
                ],
                hypothesis=Hypothesis(
                    summary="Backend API might be down",
                    confidence=0.3,
                    supporting_evidence=[],
                    contradicting_evidence=[],
                ),
                reasoning="Checking the overall container listing is the best starting point.",
            ),
        )
        mock_planner.create_initial_plan = AsyncMock(return_value=(mock_plan_response, []))

        # Second turn: propose fix based on observation
        mock_fix_response = PlannerResponse(
            action="propose_fix",
            proposed_fix=ProposedFix(
                tool_name="restart_container",
                params={"container_name": "target_backend-api"},
                blast_radius="Single container restart, minimal downtime.",
                rationale="Container target_backend-api exited with OOM code 137.",
                expected_outcome="Container is running and healthy",
                hypothesis=Hypothesis(
                    summary="Backend API crashed due to OOM (ExitCode 137)",
                    confidence=0.9,
                    supporting_evidence=["tc_1"],
                    contradicting_evidence=[],
                ),
            ),
        )
        mock_planner.refine = AsyncMock(return_value=(mock_fix_response, []))

        # We will patch the PlannerAgent constructor to return our mock_planner
        from unittest.mock import patch

        print("[INFO] Starting Week 4 investigation harness...")
        with patch(
            "app.orchestrator.orchestrator.PlannerAgent",
            return_value=mock_planner,
        ):
            final_state = await orchestrator.investigate(
                goal="My backend API is failing with status 502"
            )

        print(f"[SUCCESS] Investigation complete. Final state: {final_state.value}")

        # 5. Verify database audit trails
        incident_id = orchestrator.incident_id
        assert incident_id is not None

        # Verify state transitions
        transitions = await crud.get_state_history(session, incident_id)
        print("\n[INFO] State transition audit trail:")
        for t in transitions:
            print(f"  {t.from_state or 'START'} -> {t.to_state} | Reason: {t.reason}")

        # Verify tool calls
        tool_calls = await crud.get_tool_call_history(session, incident_id)
        print("\n[INFO] Tool call execution log:")
        for tc in tool_calls:
            print(
                f"  {tc.id}: {tc.tool_name} | "
                f"Success: {bool(tc.success)} | "
                f"Duration: {tc.duration_ms}ms"
            )

        # Verify hypothesis history
        hypotheses = await crud.get_hypothesis_history(session, incident_id)
        print("\n[INFO] Hypothesis evolution trail:")
        for h in hypotheses:
            print(f"  Summary: {h.summary} | Confidence: {h.confidence}")

        # Assertions
        from app.orchestrator.state_machine import IncidentState

        assert final_state == IncidentState.AWAITING_APPROVAL
        assert len(transitions) >= 3  # RECEIVED -> INVESTIGATING -> AWAITING_APPROVAL
        assert len(tool_calls) == 1
        assert len(hypotheses) == 2  # Initial hypothesis + Propose Fix hypothesis

    await dispose_engine()
    # dispose_engine() only tears down the module-level engine; disposing the
    # local handle too releases aiosqlite's non-daemon worker threads, so the
    # script exits instead of printing SUCCESS and hanging.
    await engine.dispose()

    # Clean up DB
    try:
        if settings.db_path.exists():
            settings.db_path.unlink()
    except Exception:
        pass


if __name__ == "__main__":
    asyncio.run(run_harness())
