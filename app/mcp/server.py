"""Model Context Protocol (MCP) server adapter implementing stdio transport (§9, Week 9)."""

import asyncio
import json
import typing

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.db import crud
from app.db.models import Base
from app.db.session import init_engine
from app.observability.logging import get_logger, setup_logging
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.runner import InvestigationRunner
from app.orchestrator.state_machine import IncidentState
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry

logger = get_logger(__name__)

# Initialize MCP Server
app = Server("warden")


# Global server states initialized on run
_engine = None
_docker_client: DockerClientWrapper | None = None
_registry = None

# The background investigation runner, built lazily for the current engine and
# registry so a test that swaps either gets a runner bound to the new ones.
_runner: InvestigationRunner | None = None
_runner_key: tuple[int, int] | None = None


# MCP tools that cannot do anything useful without the Docker API.
DOCKER_DEPENDENT_TOOLS: frozenset[str] = frozenset({"start_investigation", "approve_action"})

DOCKER_UNAVAILABLE_MESSAGE = (
    "Error: Docker is not reachable, so Warden cannot investigate or apply fixes. "
    "Nothing was started or approved. Start Docker and try again; "
    "get_incident_status still works in the meantime."
)


async def _docker_ready() -> bool:
    """Return True if Docker is reachable, connecting first if it was down at start-up."""
    if _docker_client is None:
        # Resources were injected directly (tests); trust the given registry.
        return True
    return await _docker_client.ensure_connected()


def _get_runner() -> InvestigationRunner:
    """Return the runner bound to the current engine and registry."""
    global _runner, _runner_key
    if _engine is None or _registry is None:
        raise RuntimeError("MCP server resources are not initialized.")
    key = (id(_engine), id(_registry))
    if _runner is None or _runner_key != key:
        _runner = InvestigationRunner(
            async_sessionmaker(_engine, expire_on_commit=False), _registry
        )
        _runner_key = key
    return _runner


@app.list_tools()  # type: ignore[no-untyped-call, untyped-decorator]
async def list_tools() -> list[types.Tool]:
    """Expose the high-level orchestration capabilities as MCP tools."""
    return [
        types.Tool(
            name="start_investigation",
            description=(
                "Start an autonomous SRE investigation for a target goal or failure symptom."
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


@app.call_tool()  # type: ignore[untyped-decorator]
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

            # Investigating and executing fixes both need Docker; reading status
            # does not. Check before anything is created or approved.
            if name in DOCKER_DEPENDENT_TOOLS and not await _docker_ready():
                return [types.TextContent(type="text", text=DOCKER_UNAVAILABLE_MESSAGE)]

            if name == "start_investigation":
                goal = arguments["goal"]
                context = arguments.get("context")

                # Create the incident synchronously to generate the incident ID
                incident_id = await orchestrator.create_investigation(goal, context)
                await session.commit()

                # Investigations take minutes; a synchronous call would time out
                # any MCP client. The shared runner drives it in the background.
                _get_runner().start(incident_id, goal, context)

                result = {
                    "incident_id": incident_id,
                    "state": "RECEIVED",
                    "requires_approval": False,
                    "approval_token": None,
                    "message": (
                        "Investigation started in the background. Please wait a few seconds "
                        "and use the `get_incident_status` tool with this incident_id to check "
                        "the progress or see if a fix proposal requires your approval."
                    ),
                }

                # Return clean JSON string immediately
                return [types.TextContent(type="text", text=json.dumps(result, indent=2))]

            elif name == "get_incident_status":
                inc_id = arguments["incident_id"]
                incident = await crud.get_incident(session, inc_id)
                if not incident:
                    raise ValueError(f"Incident {inc_id} not found.")

                transitions = await crud.get_state_history(session, inc_id)
                tool_calls = await crud.get_tool_call_history(session, inc_id)
                report = await crud.get_report(session, inc_id)

                # Fetch pending approval token if any
                approval_rec = await crud.get_pending_approval(session, inc_id)
                token = approval_rec.token if approval_rec else None

                result = {
                    "incident_id": incident.id,
                    "state": incident.state,
                    "goal": incident.goal,
                    "created_at": incident.created_at,
                    "resolved_at": incident.resolved_at,
                    "approval_token": token,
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

                # Else decision == "approve". The fix is committed before
                # verification runs, so a verifier failure escalates rather than
                # erasing the record of an action that already happened.
                outcome = await orchestrator.approve_and_execute(token)

                # A failed verification loops back to INVESTIGATING; drive the
                # next investigation in the background rather than stranding it.
                resumed = False
                if outcome.state == IncidentState.INVESTIGATING and get_settings().auto_investigate:
                    resumed = await _get_runner().resume_incident(inc_id)

                # Report the state the machine is actually in.
                result = {
                    "incident_id": inc_id,
                    "state": outcome.state.value,
                    "status": "resolved" if outcome.verification_passed else "not_resolved",
                    "tool_executed": outcome.tool_name,
                    "execution_success": outcome.execution_success,
                    "verification_passed": outcome.verification_passed,
                    "evidence": outcome.verification_evidence,
                    "explanation": outcome.explanation,
                    "investigation_resumed": resumed,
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

    # 2. Init resources
    _engine = await init_engine(settings.db_path)
    # Create any missing tables, as the API does: pointed at a fresh database the
    # server would otherwise fail every call with "no such table".
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Docker being down must not stop the server from starting: an MCP client
    # would only see "server failed to start", with no hint why. Investigations
    # and approvals check for Docker per call and say so plainly instead.
    _docker_client = DockerClientWrapper(
        base_url=settings.docker_base_url,
        managed_prefix=settings.managed_container_prefix,
    )
    if not await _docker_client.ensure_connected():
        logger.warning("mcp.docker_unavailable_at_start", base_url=settings.docker_base_url)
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
