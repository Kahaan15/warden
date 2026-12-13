"""Explicit incident state machine — states + transitions (Week 3, §12).

Implemented as an Enum + a TRANSITIONS dict that the Orchestrator checks
before every transition. Illegal transitions raise, never silently happen.
"""

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Incident, StateTransition
from app.observability.logging import get_logger
from app.observability.metrics import WARDEN_INCIDENTS_TOTAL

logger = get_logger(__name__)


class IncidentState(StrEnum):
    """The potential phases of an SRE incident lifecycle (§12.1)."""

    RECEIVED = "RECEIVED"
    INVESTIGATING = "INVESTIGATING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING_FIX = "EXECUTING_FIX"
    VERIFYING = "VERIFYING"
    # Terminal states
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"
    CLOSED_NO_ACTION = "CLOSED_NO_ACTION"
    EXPIRED = "EXPIRED"


# Terminal states defined for quick lookup
TERMINAL_STATES: frozenset[IncidentState] = frozenset(
    {
        IncidentState.RESOLVED,
        IncidentState.ESCALATED,
        IncidentState.CLOSED_NO_ACTION,
        IncidentState.EXPIRED,
    }
)


# Strict transition graph validation table (§12.1)
TRANSITIONS: dict[IncidentState, set[IncidentState]] = {
    IncidentState.RECEIVED: {
        IncidentState.INVESTIGATING,
    },
    IncidentState.INVESTIGATING: {
        IncidentState.INVESTIGATING,  # Hypothesis refinement loop
        IncidentState.AWAITING_APPROVAL,
        IncidentState.ESCALATED,
    },
    IncidentState.AWAITING_APPROVAL: {
        IncidentState.EXECUTING_FIX,
        IncidentState.CLOSED_NO_ACTION,
        IncidentState.EXPIRED,
    },
    IncidentState.EXECUTING_FIX: {
        IncidentState.VERIFYING,
    },
    IncidentState.VERIFYING: {
        IncidentState.RESOLVED,
        IncidentState.INVESTIGATING,  # Loop back on verification failure
        IncidentState.ESCALATED,
    },
    # Terminal states have no outgoing transitions
    IncidentState.RESOLVED: set(),
    IncidentState.ESCALATED: set(),
    IncidentState.CLOSED_NO_ACTION: set(),
    IncidentState.EXPIRED: set(),
}


class IllegalStateTransitionError(ValueError):
    """Raised when trying to perform an invalid state machine transition."""

    def __init__(
        self, incident_id: str, from_state: IncidentState, to_state: IncidentState
    ) -> None:
        super().__init__(
            f"Illegal state transition for incident '{incident_id}': "
            f"cannot transition from '{from_state}' to '{to_state}'."
        )
        self.incident_id = incident_id
        self.from_state = from_state
        self.to_state = to_state


async def transition_incident(
    session: AsyncSession,
    incident_id: str,
    to_state: IncidentState,
    reason: str | None = None,
) -> StateTransition:
    """Transition an incident to a new state after validating the graph.

    Performs a row-level lock on the incident to prevent concurrent state changes,
    appends to the state transition audit log, updates the incident state, and
    sets resolved_at if the state is terminal.

    Args:
        session: Async database session.
        incident_id: Unique identifier of the target incident.
        to_state: Target state to transition to.
        reason: Optional description of why this transition occurred.

    Returns:
        The created StateTransition record.

    Raises:
        ValueError: If the incident does not exist.
        IllegalStateTransitionError: If the transition violates graph rules.
    """
    # Fetch with FOR UPDATE row locking to prevent race conditions (§12.3)
    stmt = select(Incident).where(Incident.id == incident_id).with_for_update()
    result = await session.execute(stmt)
    incident = result.scalar_one_or_none()

    if incident is None:
        raise ValueError(f"Incident '{incident_id}' not found.")

    from_state = IncidentState(incident.state)

    # Validate transition path against graph
    to_state = IncidentState(to_state)
    allowed_states = TRANSITIONS.get(from_state, set())
    if to_state not in allowed_states:
        raise IllegalStateTransitionError(incident_id, from_state, to_state)

    now_str = datetime.now(UTC).isoformat()

    # Append to immutable state history table
    transition = StateTransition(
        incident_id=incident_id,
        from_state=from_state.value,
        to_state=to_state.value,
        reason=reason,
        transitioned_at=now_str,
    )
    session.add(transition)

    # Update the Incident row
    incident.state = to_state.value
    incident.updated_at = now_str
    if to_state in TERMINAL_STATES:
        incident.resolved_at = now_str

    # Increment Prometheus metrics counter
    WARDEN_INCIDENTS_TOTAL.labels(state=to_state.value).inc()

    logger.info(
        "incident.state_transitioned",
        incident_id=incident_id,
        from_state=from_state.value,
        to_state=to_state.value,
        reason=reason,
    )

    return transition
