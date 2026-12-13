"""Week 8 milestone verification — Repeatable Failure Injection Harness.

Executes all 5 chaos engineering scenarios and asserts correct orchestrator lifecycle handling.
"""

import asyncio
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
from tests.failure_injection.scenarios import get_scenario, is_docker_available


async def run_scenario_harness(scenario_name: str) -> None:
    print(f"\n[INFO] Starting harness test for scenario: '{scenario_name}'...")
    scenario = get_scenario(scenario_name)

    # 1. Inject failure
    await scenario.inject()

    try:
        # 2. Setup database engine and orchestrator
        settings = get_settings()
        db_path = settings.db_path.parent / f"week8_harness_{uuid.uuid4().hex[:8]}.db"
        engine = await init_engine(db_path)

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with AsyncSession(engine, expire_on_commit=False) as session:
            mock_docker = AsyncMock()
            if not is_docker_available():
                if scenario_name == "oom_kill":
                    mock_docker.list_containers.return_value = [
                        {
                            "Names": ["/target_backend-api"],
                            "State": "exited",
                            "Status": "Exited (137) 2 minutes ago",
                        }
                    ]
                    mock_docker.get_container_logs.return_value = {"logs": "OOM Killed"}
                elif scenario_name == "dependency_outage":
                    mock_docker.list_containers.return_value = [
                        {
                            "Names": ["/target_postgres"],
                            "State": "exited",
                            "Status": "Exited (0) 5 minutes ago",
                        }
                    ]
                elif scenario_name == "bad_deploy":
                    mock_docker.list_containers.return_value = [
                        {
                            "Names": ["/target_backend-api"],
                            "State": "running",
                            "Status": "unhealthy",
                        }
                    ]
                    mock_docker.get_container_logs.return_value = {
                        "logs": "RuntimeError: Deliberate Bad Deploy Crash"
                    }
                elif scenario_name == "disk_pressure":
                    mock_docker.system_df.return_value = {
                        "Images": [],
                        "Containers": [{"SizeRw": 300 * 1024 * 1024}],
                        "Volumes": [],
                    }
                elif scenario_name == "slow_death":
                    mock_docker.list_containers.return_value = [
                        {
                            "Names": ["/target_backend-api"],
                            "State": "running",
                            "Status": "healthy",
                        }
                    ]

                mock_docker.restart_container.return_value = {
                    "status": "restarted",
                    "container_name": "target_backend-api",
                }
                mock_docker._validate_container_name = lambda name: None

            docker_client = DockerClientWrapper(
                base_url=settings.docker_base_url,
                managed_prefix="target_",
            )
            if not is_docker_available():
                docker_client.client = mock_docker

            registry = create_registry(docker_client)
            orchestrator = Orchestrator(session, registry)

            # Mock Planner agent responses
            mock_planner_resp = MagicMock()
            mock_planner_resp.output = PlannerResponse(
                action="propose_fix",
                proposed_fix={
                    "tool_name": "restart_container",
                    "params": {"container_name": "target_backend-api"},
                    "blast_radius": "single restart",
                    "rationale": f"Resolving failure for {scenario_name}",
                    "expected_outcome": "Container starts accepting HTTP requests",
                    "hypothesis": {
                        "summary": scenario.expected_root_cause,
                        "confidence": 0.9,
                        "supporting_evidence": [],
                        "contradicting_evidence": [],
                    },
                },
            )
            mock_planner_resp.all_messages = lambda: []

            # Mock Verifier responses
            mock_verifier_resp = MagicMock()
            mock_verifier_resp.output = VerifierResponse(
                action="complete",
                outcome=VerificationOutcome(
                    passed=True,
                    evidence=["Service is healthy"],
                    explanation="Incident resolved",
                ),
            )

            # Mock Reporter response
            mock_reporter_resp = MagicMock()
            mock_reporter_resp.output = ReporterResponse(
                markdown="# Outage postmortem report",
                json_summary=ReporterSummary(
                    incident_id="inc_scen_harness",
                    goal=f"Fix {scenario_name}",
                    final_state="RESOLVED",
                    root_cause=scenario.expected_root_cause,
                    fix_applied="restart_container",
                    verification_passed=True,
                    evidence_citations=[],
                    duration_ms=1200,
                ),
            )

            # Drive state machine
            patch_run = patch(
                "pydantic_ai.Agent.run",
                side_effect=[mock_planner_resp, mock_verifier_resp, mock_reporter_resp],
            )
            patch_emb = patch(
                "app.memory.retrieval.embed_text",
                return_value=[1.0] + [0.0] * 127,
            )

            with patch_run, patch_emb:
                # investigate triggers the loop
                state = await orchestrator.investigate(
                    goal=f"Check target stack for {scenario_name}"
                )
                assert state == IncidentState.AWAITING_APPROVAL

                # Fetch pending approval token and approve
                from app.db import crud

                inc_id = orchestrator.incident_id
                assert inc_id is not None

                approval_rec = await crud.get_pending_approval(session, inc_id)
                assert approval_rec is not None
                token = approval_rec.token

                await orchestrator.approve(token)
                observed: IncidentState | None = orchestrator.current_state
                assert observed == IncidentState.EXECUTING_FIX

                # Execute fix
                await orchestrator.execute_fix(
                    tool_name="restart_container",
                    params_dict={"container_name": "target_backend-api"},
                    approval_token=token,
                )
                observed = orchestrator.current_state
                assert observed == IncidentState.VERIFYING

                # Verify
                passed, _, _ = await orchestrator.run_verification_loop()
                assert passed is True
                observed = orchestrator.current_state
                assert observed == IncidentState.RESOLVED

                # Assert report and memory generated successfully
                report = await crud.get_report(session, inc_id)
                assert report is not None
                assert scenario.expected_root_cause in report.json_summary
                print(f"[SUCCESS] Scenario '{scenario_name}' completed successfully.")

        await dispose_engine()
        # dispose_engine() only tears down the module-level engine; disposing
        # the local handle too releases aiosqlite's non-daemon worker threads,
        # so the script exits instead of printing SUCCESS and hanging.
        await engine.dispose()

        # Clean database temp file
        if db_path.exists():
            import contextlib
            import os

            with contextlib.suppress(Exception):
                os.remove(db_path)

    finally:
        # 3. Clean/restore target stack
        await scenario.clean()


async def main() -> None:
    print("[INFO] Starting Week 8 Failure Injection Harness validation...")
    scenarios = ["oom_kill", "dependency_outage", "bad_deploy", "disk_pressure", "slow_death"]
    for name in scenarios:
        await run_scenario_harness(name)
    print("\n[SUCCESS] Week 8 harness runs completed. All failure scenarios verified successfully.")


if __name__ == "__main__":
    asyncio.run(main())
