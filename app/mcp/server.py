"""Model Context Protocol (MCP) server adapter implementing stdio transport (§9, Week 9)."""

import asyncio
import json
import typing

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import crud
from app.db.session import init_engine
from app.observability.logging import get_logger, setup_logging
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry

logger = get_logger(__name__)

# Initialize MCP Server
app = Server("warden")


# Global server states initialized on run
_engine = None
_docker_client = None
_registry = None


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    """Expose the high-level orchestration capabilities as MCP tools."""
    return [
        types.Tool(
            name="start_investigation",
            description=(
                "Start an autonomous SRE investigation for a target goal "
                "or failure symptom."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "goal": {
                        "type": "string",
                        "description": (
                            "The description of the symptom or objective to investigate."
                        ),
                    },
                    "context": {
                        "type": "object",
                        "description": "Optional metadata / context to pass to the orchestrator.",
                    },
                },
                "required": ["goal"],
            },
        ),
        types.Tool(
            name="get_incident_status",
            description="Retrieve status metrics and current state history for a given incident.",
            inputSchema={
                "type": "object",
                "properties": {
                    "incident_id": {
                        "type": "string",
                        "description": "The unique incident identifier.",
                    }
                },
                "required": ["incident_id"],
            },
        ),
        types.Tool(
            name="approve_action",
            description="Provide a human-in-the-loop decision for a pending write action.",
            inputSchema={
                "type": "object",
                "properties": {
                    "incident_id": {
                        "type": "string",
                        "description": "The unique incident identifier.",
                    },
                    "approval_token": {
                        "type": "string",
                        "description": "The parameter-scoped single-use approval token.",
                    },
                    "decision": {
                        "type": "string",
                        "enum": ["approve", "reject"],
                        "description": "The approval decision.",
                    },
                },
                "required": ["incident_id", "approval_token", "decision"],
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict[str, typing.Any]) -> list[types.TextContent]:
    """Execute the target SRE tool and return the output result."""
    global _engine, _registry

    if _engine is None or _registry is None:
        return [
            types.TextContent(
                type="text", text="Error: Database engine or tool registry not initialized."
            )
        ]

    try:
        async with AsyncSession(_engine, expire_on_commit=False) as session:
            orchestrator = Orchestrator(session, _registry)

            if name == "start_investigation":
                goal = arguments["goal"]
                context = arguments.get("context")
                # Trigger investigation in background or wait for AWAITING_APPROVAL/ESCALATED
                state = await orchestrator.investigate(goal=goal, context=context)

                # Fetch generated incident metadata
                inc_id = orchestrator.incident_id
                approval_rec = await crud.get_pending_approval(session, inc_id) if inc_id else None
                token = approval_rec.token if approval_rec else None

                result = {
                    "incident_id": inc_id,
                    "state": state.value if state else None,
                    "requires_approval": state == IncidentState.AWAITING_APPROVAL,
                    "approval_token": token,
                    "message": (
                        "Investigation generated a fix proposal awaiting approval."
                        if state == IncidentState.AWAITING_APPROVAL
                        else "Investigation complete or escalated."
                    ),
                }

                await session.commit()
                # Return clean JSON string
                return [types.TextContent(type="text", text=json.dumps(result, indent=2))]

            elif name == "get_incident_status":
                inc_id = arguments["incident_id"]
                incident = await crud.get_incident(session, inc_id)
                if not incident:
                    raise ValueError(f"Incident {inc_id} not found.")

                transitions = await crud.get_state_history(session, inc_id)
                tool_calls = await crud.get_tool_call_history(session, inc_id)
                report = await crud.get_report(session, inc_id)

                result = {
                    "incident_id": incident.id,
                    "state": incident.state,
                    "goal": incident.goal,
                    "created_at": incident.created_at,
                    "resolved_at": incident.resolved_at,
                    "history": [
                        {
                            "from_state": t.from_state if t.from_state else None,
                            "to_state": t.to_state,
                            "reason": t.reason,
                            "transitioned_at": t.transitioned_at,
                        }
                        for t in transitions
                    ],
                    "tool_calls_audits": [
                        {
                            "tool_name": tc.tool_name,
                            "kind": tc.kind,
                            "success": bool(tc.success),
                            "duration_ms": tc.duration_ms,
                        }
                        for tc in tool_calls
                    ],
                    "sre_report": report.markdown if report else None,
                }
                return [types.TextContent(type="text", text=json.dumps(result, indent=2))]

            elif name == "approve_action":
                inc_id = arguments["incident_id"]
                token = arguments["approval_token"]
                decision = arguments["decision"]

                # Load existing incident
                await orchestrator.resume(inc_id)

                if decision == "reject":
                    await orchestrator.reject(token)
                    await session.commit()
                    result = {
                        "incident_id": inc_id,
                        "status": "rejected",
                        "message": "Fix proposal has been rejected and incident closed.",
                    }
                    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]

                # Else decision == "approve"
                await orchestrator.approve(token)

                # Locate proposed fix tool details from database
                approval_rec = await crud.get_approval(session, token)
                if not approval_rec:
                    raise ValueError("No approval record matching token.")

                # Execute proposed fix
                logger.info(
                    "mcp.executing_fix",
                    incident_id=inc_id,
                    tool=approval_rec.tool_name,
                )
                await orchestrator.execute_fix(
                    tool_name=approval_rec.tool_name,
                    params_dict=json.loads(approval_rec.params_json),
                    approval_token=token,
                )

                # Verify recovery status
                passed, evidence, explanation = await orchestrator.run_verification_loop()

                await session.commit()

                result = {
                    "incident_id": inc_id,
                    "status": "resolved" if passed else "escalated",
                    "verification_passed": passed,
                    "evidence": evidence,
                    "explanation": explanation,
                }
                return [types.TextContent(type="text", text=json.dumps(result, indent=2))]

            else:
                raise ValueError(f"Unknown tool: {name}")

    except Exception as e:
        logger.exception("mcp.tool_call_failed", tool=name, error=f"{e!s}")
        return [types.TextContent(type="text", text=f"Error during execution: {e!s}")]


async def run_server() -> None:
    """Initialize resources and start standard input/output (stdio) transport loop."""
    global _engine, _docker_client, _registry

    # 1. Setup logging strictly targeting sys.stderr to avoid stdout corruption
    settings = get_settings()
    setup_logging(settings.env, settings.log_level)

    logger.info("mcp.starting_server", app="warden")

    import os
    if os.getenv("WARDEN_MOCK_AGENT") == "true":
        from unittest.mock import MagicMock

        import pydantic_ai

        from app.agents.planner.schemas import PlannerResponse
        from app.agents.reporter.schemas import ReporterResponse, ReporterSummary
        from app.agents.verifier.schemas import VerificationOutcome, VerifierResponse

        async def mock_agent_run(self, *args, **kwargs):
            result_type = getattr(self, "result_type", None)
            mock_result = MagicMock()
            if result_type == PlannerResponse:
                mock_result.output = PlannerResponse(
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
            elif result_type == VerifierResponse:
                mock_result.output = VerifierResponse(
                    action="complete",
                    outcome=VerificationOutcome(
                        passed=True,
                        evidence=["Service is healthy"],
                        explanation="Incident resolved",
                    ),
                )
            elif result_type == ReporterResponse:
                mock_result.output = ReporterResponse(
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
            return mock_result

        pydantic_ai.Agent.run = mock_agent_run

    # 2. Init resources
    _engine = await init_engine(settings.db_path)
    _docker_client = DockerClientWrapper(
        base_url=settings.docker_base_url,
        managed_prefix="target_",
    )
    _registry = create_registry(_docker_client)

    # 3. Enter stdio server context
    async with stdio_server() as (read_stream, write_stream):
        await app.run(
            read_stream,
            write_stream,
            app.create_initialization_options(),
        )


def main() -> None:
    """Executable script CLI entry point."""
    import contextlib

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run_server())


if __name__ == "__main__":
    main()
