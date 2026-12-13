"""Failure-injection *mechanics* tests (§18, Week 8).

What this file verifies: that each scenario injects cleanly, that the incident
lifecycle runs end to end over the resulting infrastructure state, that the
approval gate and audit trail behave, and that cleanup restores the stack.

What it deliberately does NOT verify: whether Warden diagnosed the fault. The
agents here are mocked, and a mocked hypothesis proves nothing about
diagnosis — an earlier version of this file asserted that
``scenario.expected_root_cause`` appeared in a report whose root cause had been
set to that same constant, which is a tautology.

Diagnosis quality is measured in ``test_diagnosis_quality.py``, against a live
model, by embedding similarity — the assertion §18.3 actually specified.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agents.planner.schemas import PlannerResponse
from app.agents.reporter.schemas import ReporterResponse, ReporterSummary
from app.agents.verifier.schemas import VerificationOutcome, VerifierResponse
from app.config import get_settings
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry
from tests.failure_injection.scenarios import get_scenario, is_docker_available


@pytest.mark.anyio
@pytest.mark.parametrize(
    "scenario_name",
    ["oom_kill", "dependency_outage", "bad_deploy", "disk_pressure", "slow_death"],
)
async def test_failure_scenario_mechanics(scenario_name: str, test_engine: AsyncEngine) -> None:
    """Inject, drive the full lifecycle with mocked agents, and restore the stack.

    Asserts plumbing only: state transitions, approval gate, report and memory
    persistence, and clean teardown. See the module docstring for why this makes
    no claim about diagnosis.
    """
    scenario = get_scenario(scenario_name)

    # 1. Inject failure
    await scenario.inject()

    try:
        # 2. Initialize orchestrator and session
        settings = get_settings()

        async with AsyncSession(test_engine, expire_on_commit=False) as session:
            # Setup mock or real Docker Client based on availability
            mock_docker = AsyncMock()
            if not is_docker_available():
                # Provide mock data representing the failure mode of the scenario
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
                    # Mock system df response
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
            if is_docker_available():
                # Against a real daemon the approved fix must really run. An
                # earlier version never connected, so every restart failed and
                # the incident "resolved" only because the Verifier is mocked.
                await docker_client.connect()
            else:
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
                    incident_id="inc_scen_1",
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

                # Execute fix — and prove it actually executed.
                fix_result = await orchestrator.execute_fix(
                    tool_name="restart_container",
                    params_dict={"container_name": "target_backend-api"},
                    approval_token=token,
                )
                assert fix_result.success, f"approved fix did not run: {fix_result.error}"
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
                # NOTE: this only confirms the report persisted the mocked
                # hypothesis verbatim — it is a round-trip check on storage, not
                # a diagnosis check. Real diagnosis is measured in
                # test_diagnosis_quality.py.
                assert scenario.expected_root_cause in report.json_summary

                memories = await crud.get_all_memories(session)
                assert len(memories) >= 1

            await docker_client.close()

    finally:
        # 3. Clean/restore target stack
        await scenario.clean()
