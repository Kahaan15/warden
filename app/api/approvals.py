"""Approval endpoints — Week 5 deliverable.

POST /incidents/{id}/approve (§7.1)
"""

from __future__ import annotations

import json
import typing

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.db import crud
from app.db.session import get_session
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState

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


@router.post(
    "/incidents/{incident_id}/approve",
    response_model=ApproveIncidentResponse,
    summary="Approve or reject a proposed fix",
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

    # Otherwise decision == "approve"
    try:
        # 1. Approve & validate token
        await orchestrator.approve(payload.approval_token)

        # 2. Extract proposed tool and parameters
        tool_name = approval_rec.tool_name
        params_dict = json.loads(approval_rec.params_json)

        # 3. Execute the fix (transitions to VERIFYING)
        result = await orchestrator.execute_fix(
            tool_name=tool_name,
            params_dict=params_dict,
            approval_token=payload.approval_token,
        )

        verification_passed = None
        verification_evidence = None

        if result.success:
            passed, evidence, _explanation = await orchestrator.run_verification_loop()
            verification_passed = passed
            verification_evidence = evidence

        state_val = (
            orchestrator.current_state.value
            if orchestrator.current_state
            else IncidentState.VERIFYING.value
        )

        return ApproveIncidentResponse(
            incident_id=incident_id,
            state=state_val,
            decision="approved",
            tool_executed=tool_name,
            execution_success=result.success,
            execution_error=result.error,
            verification_passed=verification_passed,
            verification_evidence=verification_evidence,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from e
