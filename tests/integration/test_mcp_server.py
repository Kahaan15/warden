"""Integration tests for Warden Model Context Protocol (MCP) server tools (§9, Week 9)."""

import asyncio
import json
import typing
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.planner.schemas import PlannerResponse
from app.agents.reporter.schemas import ReporterResponse, ReporterSummary
from app.agents.verifier.schemas import VerificationOutcome, VerifierResponse
from app.mcp.server import call_tool, list_tools
from app.orchestrator.state_machine import IncidentState


@pytest.mark.anyio
async def test_mcp_list_tools() -> None:
    """Verify that MCP server correctly registers and list tools."""
    tools = await list_tools()
    names = [t.name for t in tools]
    assert "start_investigation" in names
    assert "get_incident_status" in names
    assert "approve_action" in names


@pytest.mark.anyio
async def test_mcp_server_flow_integration(test_engine: AsyncEngine) -> None:
    """Run E2E lifecycle via direct MCP tool calls."""
    # Patch global engine in mcp.server module
    with patch("app.mcp.server._engine", test_engine):
        mock_docker = AsyncMock()
        mock_docker.restart_container.return_value = {"status": "restarted"}
        mock_docker._validate_container_name = lambda name: None

        from app.tools.docker_client import DockerClientWrapper
        from app.tools.registry import create_registry

        docker_client = DockerClientWrapper(base_url="mock://", managed_prefix="target_")
        docker_client.client = mock_docker
        registry = create_registry(docker_client)

        with patch("app.mcp.server._registry", registry):
            # 1. Mock Planner Agent Response
            mock_planner_resp = MagicMock()
            mock_planner_resp.output = PlannerResponse(
                action="propose_fix",
                proposed_fix={
                    "tool_name": "restart_container",
                    "params": {"container_name": "target_backend-api"},
                    "blast_radius": "single restart",
                    "rationale": "Symptom resolution test",
                    "expected_outcome": "Container starts accepting HTTP requests",
                    "hypothesis": {
                        "summary": "Target backend container crashed",
                        "confidence": 0.9,
                        "supporting_evidence": [],
                        "contradicting_evidence": [],
                    },
                },
            )
            mock_planner_resp.all_messages = lambda: []

            # Mock Verifier Response
            mock_verifier_resp = MagicMock()
            mock_verifier_resp.output = VerifierResponse(
                action="complete",
                outcome=VerificationOutcome(
                    passed=True,
                    evidence=["Service is healthy"],
                    explanation="Incident resolved",
                ),
            )

            # Mock Reporter Response
            mock_reporter_resp = MagicMock()
            mock_reporter_resp.output = ReporterResponse(
                markdown="# Outage report",
                json_summary=ReporterSummary(
                    incident_id="inc_mcp_test",
                    goal="Fix container crash",
                    final_state="RESOLVED",
                    root_cause="Target backend container crashed",
                    fix_applied="restart_container",
                    verification_passed=True,
                    evidence_citations=[],
                    duration_ms=1000,
                ),
            )

            patch_run = patch(
                "pydantic_ai.Agent.run",
                side_effect=[mock_planner_resp, mock_verifier_resp, mock_reporter_resp],
            )
            patch_emb = patch(
                "app.memory.retrieval.embed_text",
                return_value=[1.0] + [0.0] * 127,
            )

            with patch_run, patch_emb:
                # ── Step 1: Start Investigation ──
                args_start = {"goal": "backend container failed"}
                res_start_list = await call_tool("start_investigation", args_start)
                assert len(res_start_list) == 1
                res_start = json.loads(res_start_list[0].text)

                inc_id = res_start["incident_id"]
                assert inc_id is not None
                # start_investigation is asynchronous by design: a synchronous
                # call would block an MCP client for the whole investigation.
                assert res_start["state"] == IncidentState.RECEIVED.value

                # ── Step 2: Poll until a fix awaits approval ──
                token = None
                res_status: dict[str, typing.Any] = {}
                for _ in range(120):
                    res_status_list = await call_tool(
                        "get_incident_status", {"incident_id": inc_id}
                    )
                    res_status = json.loads(res_status_list[0].text)
                    token = res_status.get("approval_token")
                    if token:
                        break
                    await asyncio.sleep(0.25)

                assert token is not None, (
                    f"no approval token appeared; last state {res_status.get('state')}"
                )
                assert res_status["state"] == IncidentState.AWAITING_APPROVAL.value

                # ── Step 3: Approve and Execute Fix ──
                args_approve = {
                    "incident_id": inc_id,
                    "approval_token": token,
                    "decision": "approve",
                }
                res_approve_list = await call_tool("approve_action", args_approve)
                res_approve = json.loads(res_approve_list[0].text)
                assert res_approve["verification_passed"] is True
                assert res_approve["status"] == "resolved"
                assert res_approve["state"] == IncidentState.RESOLVED.value

                # ── Step 4: Get Incident Status (Resolved) ──
                res_status_list2 = await call_tool("get_incident_status", {"incident_id": inc_id})
                res_status2 = json.loads(res_status_list2[0].text)
                assert res_status2["state"] == IncidentState.RESOLVED.value
                assert "Outage report" in res_status2["sre_report"]
