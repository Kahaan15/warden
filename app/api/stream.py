"""Server-Sent Events stream of incident progress (§7.1).

``GET /incidents/{id}/stream`` emits state transitions and tool calls as they
are recorded, so a client can watch an investigation unfold instead of polling.
The demo script (§29) leans on this to show tool calls streaming live while the
Planner works.

The stream reads from the same append-only audit tables everything else reads
from — it introduces no second source of truth, and anything it shows is a row
that exists in the database.
"""

from __future__ import annotations

import asyncio
import json
import typing

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from app.db import crud
from app.db.session import get_session, get_session_factory
from app.observability.logging import get_logger
from app.orchestrator.state_machine import TERMINAL_STATES, IncidentState

if typing.TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

router = APIRouter()
logger = get_logger(__name__)

# How often to look for new audit rows, and how long to stream before giving up.
POLL_INTERVAL_SECONDS = 1.0
MAX_STREAM_SECONDS = 1800


def _sse(event: str, data: dict[str, typing.Any]) -> str:
    """Format one Server-Sent Event frame."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _incident_events(
    session_factory: async_sessionmaker[AsyncSession], incident_id: str
) -> AsyncGenerator[str, None]:
    """Yield SSE frames for an incident until it reaches a terminal state.

    Every poll opens a fresh session. The investigation writes from a different
    session, and a long-lived one here would keep serving the ``Incident`` row
    from its identity map — the stream would see new transition rows but never
    the incident's new state, so it would never emit ``complete``.

    Args:
        session_factory: Opens a short-lived session per poll.
        incident_id: Incident to follow.

    Yields:
        Formatted SSE frames.
    """
    seen_transitions = 0
    seen_tool_calls = 0
    elapsed = 0.0
    first = True

    while elapsed < MAX_STREAM_SECONDS:
        async with session_factory() as session:
            current = await crud.get_incident(session, incident_id)
            if current is None:
                yield _sse("error", {"incident_id": incident_id, "detail": "incident not found"})
                return
            if first:
                yield _sse(
                    "snapshot",
                    {"incident_id": current.id, "state": current.state, "goal": current.goal},
                )
                first = False

            transitions = list(await crud.get_state_history(session, incident_id))
            tool_calls = list(await crud.get_tool_call_history(session, incident_id))

        for transition in transitions[seen_transitions:]:
            yield _sse(
                "state_transition",
                {
                    "from_state": transition.from_state,
                    "to_state": transition.to_state,
                    "reason": transition.reason,
                    "transitioned_at": transition.transitioned_at,
                },
            )
        seen_transitions = len(transitions)

        for call in tool_calls[seen_tool_calls:]:
            yield _sse(
                "tool_call",
                {
                    "tool_call_id": call.id,
                    "tool_name": call.tool_name,
                    "kind": call.kind,
                    "success": bool(call.success),
                    "duration_ms": call.duration_ms,
                    "started_at": call.started_at,
                },
            )
        seen_tool_calls = len(tool_calls)

        if IncidentState(current.state) in TERMINAL_STATES:
            yield _sse("complete", {"incident_id": incident_id, "state": current.state})
            return

        await asyncio.sleep(POLL_INTERVAL_SECONDS)
        elapsed += POLL_INTERVAL_SECONDS

    yield _sse("timeout", {"incident_id": incident_id, "seconds": MAX_STREAM_SECONDS})


@router.get(
    "/incidents/{incident_id}/stream",
    tags=["incidents"],
    summary="Stream incident progress as Server-Sent Events",
)
async def stream_incident(
    incident_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    """Stream state transitions and tool calls for an incident as they happen."""
    incident = await crud.get_incident(session, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident '{incident_id}' not found.",
        )

    logger.info("api.stream_opened", incident_id=incident_id)

    return StreamingResponse(
        _incident_events(get_session_factory(), incident_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
