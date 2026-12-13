"""Incident endpoints — Week 3 deliverable.

POST /incidents, GET /incidents/{id}, GET /incidents, etc. (§7.1)
"""

from __future__ import annotations

import typing

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.api.idempotency import idempotency_key, recall, remember
from app.config import get_settings
from app.db import crud
from app.db.session import get_session
from app.orchestrator.orchestrator import Orchestrator
from app.security.auth import verify_api_token

if typing.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


# ── Pydantic Request / Response Schemas ──────────────────────


class CreateIncidentRequest(BaseModel):
    """Payload to start a new incident investigation."""

    goal: str = Field(..., description="The objective or failure symptom to investigate.")
    context: dict[str, typing.Any] | None = Field(
        None, description="Optional diagnostic context (e.g. service_hint)."
    )


class IncidentResponse(BaseModel):
    """Basic incident details."""

    incident_id: str
    state: str
    goal: str
    created_at: str
    updated_at: str
    resolved_at: str | None


class StateTransitionResponse(BaseModel):
    """Audit record of a state transition."""

    from_state: str | None
    to_state: str
    reason: str | None
    transitioned_at: str


class ToolCallResponse(BaseModel):
    """Audit record of a tool call."""

    id: str
    tool_name: str
    kind: str
    success: bool
    duration_ms: int | None
    started_at: str


class HypothesisResponse(BaseModel):
    """Response schema for a persisted hypothesis."""

    summary: str
    confidence: float
    supporting_evidence_json: str | None = None
    contradicting_evidence_json: str | None = None
    created_at: str


class PendingApprovalResponse(BaseModel):
    """Pending approval details."""

    approval_token: str
    tool_name: str
    params_json: str
    expires_at: str
    issued_at: str
    expected_outcome: str | None = None


class IncidentDetailResponse(IncidentResponse):
    """Detailed incident representation, including complete audit trails."""

    state_history: list[StateTransitionResponse]
    tool_calls: list[ToolCallResponse]
    pending_approval: PendingApprovalResponse | None = None


# ── Handlers ─────────────────────────────────────────────────


@router.post(
    "/",
    response_model=IncidentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start an SRE investigation",
    dependencies=[Depends(verify_api_token)],
)
async def create_incident(
    payload: CreateIncidentRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    idem_key: str | None = Depends(idempotency_key),
) -> IncidentResponse:
    """Create an incident and start investigating it in the background.

    Returns at once in RECEIVED state; the investigation proceeds without the
    caller waiting. Honours ``Idempotency-Key``: agent clients retry, and a retry
    must not open a second investigation into the same problem (§7.4).
    """
    if idem_key is not None:
        cached = recall(idem_key)
        if cached is not None:
            return IncidentResponse.model_validate(cached[1])

    registry = request.app.state.registry
    orchestrator = Orchestrator(session, registry)

    incident_id = await orchestrator.create_investigation(
        goal=payload.goal,
        context=payload.context,
    )

    incident = await crud.get_incident(session, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve created incident.",
        )

    response = IncidentResponse(
        incident_id=incident.id,
        state=incident.state,
        goal=incident.goal,
        created_at=incident.created_at,
        updated_at=incident.updated_at,
        resolved_at=incident.resolved_at,
    )

    # Commit before handing off: the investigation runs in its own session and
    # must be able to see the incident it was given.
    await session.commit()

    # Investigations take minutes, so they run in the background (§5.2). The
    # response carries the ID; progress is visible through GET and the stream.
    if get_settings().auto_investigate:
        request.app.state.runner.start(incident.id, payload.goal, payload.context)

    if idem_key is not None:
        remember(idem_key, status.HTTP_201_CREATED, response.model_dump())
    return response


@router.get(
    "/{incident_id}",
    response_model=IncidentDetailResponse,
    summary="Retrieve incident detail",
)
async def get_incident(
    incident_id: str,
    session: AsyncSession = Depends(get_session),
) -> IncidentDetailResponse:
    """Get the complete details of an incident, including history and tool logs."""
    incident = await crud.get_incident(session, incident_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident '{incident_id}' not found.",
        )

    state_history = await crud.get_state_history(session, incident_id)
    tool_calls = await crud.get_tool_call_history(session, incident_id)
    approval_rec = await crud.get_pending_approval(session, incident_id)

    pending = None
    if approval_rec:
        pending = PendingApprovalResponse(
            approval_token=approval_rec.token,
            tool_name=approval_rec.tool_name,
            params_json=approval_rec.params_json,
            expires_at=approval_rec.expires_at,
            issued_at=approval_rec.issued_at,
            expected_outcome=approval_rec.expected_outcome,
        )

    return IncidentDetailResponse(
        incident_id=incident.id,
        state=incident.state,
        goal=incident.goal,
        created_at=incident.created_at,
        updated_at=incident.updated_at,
        resolved_at=incident.resolved_at,
        state_history=[
            StateTransitionResponse(
                from_state=st.from_state,
                to_state=st.to_state,
                reason=st.reason,
                transitioned_at=st.transitioned_at,
            )
            for st in state_history
        ],
        tool_calls=[
            ToolCallResponse(
                id=tc.id,
                tool_name=tc.tool_name,
                kind=tc.kind,
                success=bool(tc.success),
                duration_ms=tc.duration_ms,
                started_at=tc.started_at,
            )
            for tc in tool_calls
        ],
        pending_approval=pending,
    )


@router.get(
    "/",
    response_model=list[IncidentResponse],
    summary="List SRE incidents",
)
async def list_incidents(
    state: str | None = Query(None, description="Filter incidents by their state."),
    limit: int = Query(20, ge=1, le=100, description="Max number of results."),
    offset: int = Query(0, ge=0, description="Pagination offset."),
    session: AsyncSession = Depends(get_session),
) -> list[IncidentResponse]:
    """List SRE incidents, optionally filtered by state."""
    incidents = await crud.list_incidents(
        session,
        state_filter=state,
        limit=limit,
        offset=offset,
    )

    return [
        IncidentResponse(
            incident_id=inc.id,
            state=inc.state,
            goal=inc.goal,
            created_at=inc.created_at,
            updated_at=inc.updated_at,
            resolved_at=inc.resolved_at,
        )
        for inc in incidents
    ]


@router.get(
    "/{incident_id}/hypotheses",
    response_model=list[HypothesisResponse],
    summary="Get incident hypothesis evolution",
)
async def get_incident_hypotheses(
    incident_id: str,
    session: AsyncSession = Depends(get_session),
) -> list[HypothesisResponse]:
    """Retrieve the full hypothesis evolution for an incident."""
    incident = await crud.get_incident(session, incident_id)
    if not incident:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident '{incident_id}' not found.",
        )
    hypotheses = await crud.get_hypothesis_history(session, incident_id)
    return [
        HypothesisResponse(
            summary=h.summary,
            confidence=h.confidence,
            supporting_evidence_json=h.supporting_evidence_json,
            contradicting_evidence_json=h.contradicting_evidence_json,
            created_at=h.created_at,
        )
        for h in hypotheses
    ]


class ReportResponse(BaseModel):
    """Incident report response schema."""

    incident_id: str
    markdown: str
    json_summary: dict[str, typing.Any]
    generated_at: str


@router.get(
    "/{incident_id}/report",
    response_model=ReportResponse,
    summary="Get SRE incident postmortem report",
)
async def get_incident_report(
    incident_id: str,
    session: AsyncSession = Depends(get_session),
) -> ReportResponse:
    """Retrieve the compiled postmortem report for a completed SRE incident."""
    incident = await crud.get_incident(session, incident_id)
    if not incident:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Incident '{incident_id}' not found.",
        )

    report = await crud.get_report(session, incident_id)
    if not report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Report for incident '{incident_id}' has not been generated yet.",
        )

    import json

    try:
        summary_dict = json.loads(report.json_summary)
    except Exception:
        summary_dict = {}

    return ReportResponse(
        incident_id=report.incident_id,
        markdown=report.markdown,
        json_summary=summary_dict,
        generated_at=report.generated_at,
    )
