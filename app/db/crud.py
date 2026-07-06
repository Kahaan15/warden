"""Database CRUD operations for Incidents, transitions, and tool calls."""

import secrets
import typing
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Approval, Hypothesis, Incident, IncidentMemory, Report, StateTransition, ToolCall


def generate_incident_id() -> str:
    """Generate a unique incident identifier (e.g. inc_7f3a2c) (§13.2)."""
    return f"inc_{secrets.token_hex(3)}"


async def create_incident(
    session: AsyncSession,
    goal: str,
    context_json: str | None = None,
) -> Incident:
    """Create a new incident record and its initial state transition.

    Args:
        session: Async database session.
        goal: The goal/description of the incident investigation.
        context_json: Optional serialized JSON context.

    Returns:
        The created Incident ORM object.
    """
    incident_id = generate_incident_id()
    now_str = datetime.now(UTC).isoformat()

    incident = Incident(
        id=incident_id,
        goal=goal,
        context_json=context_json,
        state="RECEIVED",
        created_at=now_str,
        updated_at=now_str,
    )
    session.add(incident)

    # Initial transition
    transition = StateTransition(
        incident_id=incident_id,
        from_state=None,
        to_state="RECEIVED",
        reason="Incident created",
        transitioned_at=now_str,
    )
    session.add(transition)

    return incident


async def get_incident(
    session: AsyncSession,
    incident_id: str,
) -> Incident | None:
    """Retrieve a single incident by its ID.

    Args:
        session: Async database session.
        incident_id: The unique incident identifier.

    Returns:
        The Incident object or None if not found.
    """
    stmt = select(Incident).where(Incident.id == incident_id)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def list_incidents(
    session: AsyncSession,
    state_filter: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> typing.Sequence[Incident]:
    """Retrieve a list of incidents, optionally filtered by state.

    Args:
        session: Async database session.
        state_filter: Optional state to filter incidents.
        limit: Max number of records to return.
        offset: Pagination offset.

    Returns:
        A list of Incident objects.
    """
    stmt = select(Incident)
    if state_filter:
        stmt = stmt.where(Incident.state == state_filter)
    stmt = stmt.order_by(Incident.created_at.desc()).limit(limit).offset(offset)
    result = await session.execute(stmt)
    return result.scalars().all()


async def get_state_history(
    session: AsyncSession,
    incident_id: str,
) -> typing.Sequence[StateTransition]:
    """Retrieve the full append-only state transition history for an incident.

    Args:
        session: Async database session.
        incident_id: The incident identifier.

    Returns:
        A list of StateTransition objects ordered chronologically.
    """
    stmt = (
        select(StateTransition)
        .where(StateTransition.incident_id == incident_id)
        .order_by(StateTransition.transitioned_at.asc())
    )
    result = await session.execute(stmt)
    return result.scalars().all()


async def get_tool_call_history(
    session: AsyncSession,
    incident_id: str,
) -> typing.Sequence[ToolCall]:
    """Retrieve all logged tool calls for an incident.

    Args:
        session: Async database session.
        incident_id: The incident identifier.

    Returns:
        A list of ToolCall objects ordered chronologically.
    """
    stmt = (
        select(ToolCall)
        .where(ToolCall.incident_id == incident_id)
        .order_by(ToolCall.started_at.asc())
    )
    result = await session.execute(stmt)
    return result.scalars().all()


async def create_hypothesis(
    session: AsyncSession,
    incident_id: str,
    summary: str,
    confidence: float,
    supporting_evidence: list[str] | None = None,
    contradicting_evidence: list[str] | None = None,
) -> Hypothesis:
    """Persist a Planner-generated hypothesis to the audit trail.

    Args:
        session: Async database session.
        incident_id: The parent incident ID.
        summary: One-sentence root-cause hypothesis.
        confidence: Confidence score (0.0-1.0).
        supporting_evidence: List of tool_call_ids supporting this.
        contradicting_evidence: List of tool_call_ids contradicting this.

    Returns:
        The created Hypothesis ORM object.
    """
    import json
    now_str = datetime.now(UTC).isoformat()

    hypothesis = Hypothesis(
        incident_id=incident_id,
        summary=summary,
        confidence=confidence,
        supporting_evidence_json=(
            json.dumps(supporting_evidence) if supporting_evidence else None
        ),
        contradicting_evidence_json=(
            json.dumps(contradicting_evidence) if contradicting_evidence else None
        ),
        created_at=now_str,
    )
    session.add(hypothesis)
    return hypothesis


async def get_hypothesis_history(
    session: AsyncSession,
    incident_id: str,
) -> typing.Sequence[Hypothesis]:
    """Retrieve all hypotheses for an incident, ordered chronologically.

    Args:
        session: Async database session.
        incident_id: The incident identifier.

    Returns:
        A list of Hypothesis objects.
    """
    stmt = (
        select(Hypothesis)
        .where(Hypothesis.incident_id == incident_id)
        .order_by(Hypothesis.created_at.asc())
    )
    result = await session.execute(stmt)
    return result.scalars().all()


async def create_approval(
    session: AsyncSession,
    incident_id: str,
    tool_name: str,
    params_hash: str,
    params_json: str,
    token: str,
    expires_at: str,
    expected_outcome: str | None = None,
) -> Approval:
    """Create a new approval token record (§13.2)."""
    now_str = datetime.now(UTC).isoformat()
    approval = Approval(
        token=token,
        incident_id=incident_id,
        tool_name=tool_name,
        params_hash=params_hash,
        params_json=params_json,
        decision=None,
        expected_outcome=expected_outcome,
        issued_at=now_str,
        expires_at=expires_at,
        decided_at=None,
    )
    session.add(approval)
    return approval


async def get_approval(
    session: AsyncSession,
    token: str,
) -> Approval | None:
    """Retrieve an approval record by token, locking it for update."""
    stmt = select(Approval).where(Approval.token == token).with_for_update()
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_pending_approval(
    session: AsyncSession,
    incident_id: str,
) -> Approval | None:
    """Retrieve the active pending approval record for an incident."""
    stmt = (
        select(Approval)
        .where(Approval.incident_id == incident_id)
        .where(Approval.decision.is_(None))
        .order_by(Approval.issued_at.desc())
        .limit(1)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def create_report(
    session: AsyncSession,
    incident_id: str,
    markdown: str,
    json_summary: str,
) -> Report:
    """Create and persist a new incident report postmortem."""
    now_str = datetime.now(UTC).isoformat()
    report = Report(
        incident_id=incident_id,
        markdown=markdown,
        json_summary=json_summary,
        generated_at=now_str,
    )
    session.add(report)
    return report


async def get_report(
    session: AsyncSession,
    incident_id: str,
) -> Report | None:
    """Retrieve the report for a specific incident."""
    stmt = select(Report).where(Report.incident_id == incident_id)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def create_memory(
    session: AsyncSession,
    incident_id: str,
    embedding: bytes,
    embedding_model: str,
    summary: str,
) -> IncidentMemory:
    """Persist episodic incident memory to SQLite."""
    memory = IncidentMemory(
        incident_id=incident_id,
        embedding=embedding,
        embedding_model=embedding_model,
        summary=summary,
    )
    session.add(memory)
    return memory


async def get_all_memories(
    session: AsyncSession,
) -> typing.Sequence[IncidentMemory]:
    """Retrieve all incident memory records for precedent vector search."""
    stmt = select(IncidentMemory)
    result = await session.execute(stmt)
    return result.scalars().all()
