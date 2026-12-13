"""Approval endpoints — Week 5 deliverable.

POST /incidents/{id}/approve (§7.1)
"""

from __future__ import annotations

import typing

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db import crud
from app.db.session import get_session
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.security.auth import verify_api_token

if typing.TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


class ApproveIncidentRequest(BaseModel):
    """Payload to approve or reject a proposed fix."""

    approval_token: str = Field(..., description="Cryptographic parameter-scoped token.")
    decision: typing.Literal["approve", "reject"] = Field(
        ..., description="Either 'approve' or 'reject'."
    )


class ApproveIncidentResponse(BaseModel):
    """Result of approval endpoint invocation."""

    incident_id: str
    state: str
    decision: str
    tool_executed: str | None = None
    execution_success: bool | None = None
    execution_error: str | None = None
    verification_passed: bool | None = None
    verification_evidence: list[str] | None = None
    investigation_resumed: bool = Field(
        default=False,
        description="True when verification failed and a new investigation was started",
    )


@router.post(
    "/incidents/{incident_id}/approve",
    response_model=ApproveIncidentResponse,
    summary="Approve or reject a proposed fix",
    dependencies=[Depends(verify_api_token)],
)
async def approve_incident_fix(
    incident_id: str,
    payload: ApproveIncidentRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ApproveIncidentResponse:
    """Approve or reject a proposed write tool action, validating the token."""
    registry = request.app.state.registry
    orchestrator = Orchestrator(session, registry)

    try:
        # Resume the incident state machine context
        await orchestrator.resume(incident_id)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        ) from e

    current_state = orchestrator.current_state
    if current_state != IncidentState.AWAITING_APPROVAL:
        state_str = current_state.value if current_state else "None"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Incident is in '{state_str}' state, not AWAITING_APPROVAL.",
        )

    # Lookup approval record to get metadata if we approve
    approval_rec = await crud.get_approval(session, payload.approval_token)
    if not approval_rec or approval_rec.incident_id != incident_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provided approval token does not match this incident.",
        )

    if payload.decision == "reject":
        try:
            await orchestrator.reject(payload.approval_token)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(e),
            ) from e
        return ApproveIncidentResponse(
            incident_id=incident_id,
            state=IncidentState.CLOSED_NO_ACTION.value,
            decision="rejected",
        )

    # Otherwise decision == "approve". The fix and its audit record are
    # committed before verification begins, so a verifier failure escalates the
    # incident instead of erasing the record of an action that already ran.
    try:
        outcome = await orchestrator.approve_and_execute(payload.approval_token)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from e

    # A failed verification loops back to INVESTIGATING (§12.1). Something has to
    # drive that next investigation, and it must not hold this request open.
    resumed = False
    if outcome.state == IncidentState.INVESTIGATING and get_settings().auto_investigate:
        resumed = await request.app.state.runner.resume_incident(incident_id)

    return ApproveIncidentResponse(
        incident_id=incident_id,
        state=outcome.state.value,
        decision="approved",
        tool_executed=outcome.tool_name,
        execution_success=outcome.execution_success,
        execution_error=outcome.execution_error,
        verification_passed=outcome.verification_passed,
        verification_evidence=outcome.verification_evidence,
        investigation_resumed=resumed,
    )
