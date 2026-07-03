import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import crud
from app.orchestrator.state_machine import (
    TRANSITIONS,
    IllegalStateTransitionError,
    IncidentState,
    transition_incident,
)


async def test_all_valid_transitions_succeed(test_session: AsyncSession) -> None:
    """Iterate over all valid edges in the state transitions graph to assert they succeed."""
    # Test transitions by creating a fresh incident each time
    for from_state, allowed_tos in TRANSITIONS.items():
        for to_state in allowed_tos:
            # Create a fresh incident
            incident = await crud.create_incident(
                test_session, f"test transition {from_state} to {to_state}"
            )
            # Force the incident into from_state first (bypassing state machine validator for setup)
            incident.state = from_state.value
            await test_session.commit()

            # Execute transition
            transition = await transition_incident(
                test_session, incident.id, to_state, reason="Valid transition"
            )

            # Assertions
            updated_incident = await crud.get_incident(test_session, incident.id)
            assert updated_incident is not None
            assert updated_incident.state == to_state.value
            assert transition.from_state == from_state.value
            assert transition.to_state == to_state.value


async def test_invalid_transition_raises(test_session: AsyncSession) -> None:
    """Attempt invalid transitions to ensure IllegalStateTransitionError is raised."""
    incident = await crud.create_incident(test_session, "test invalid transition")
    # State is currently RECEIVED.
    # RECEIVED can only transition to INVESTIGATING.
    # Try to transition directly to RESOLVED.
    with pytest.raises(IllegalStateTransitionError) as exc_info:
        await transition_incident(test_session, incident.id, IncidentState.RESOLVED)

    assert exc_info.value.from_state == IncidentState.RECEIVED
    assert exc_info.value.to_state == IncidentState.RESOLVED


async def test_terminal_states_set_resolved_at(test_session: AsyncSession) -> None:
    """Assert that transitioning to terminal states sets the resolved_at timestamp."""
    terminal_states = [
        IncidentState.RESOLVED,
        IncidentState.ESCALATED,
        IncidentState.CLOSED_NO_ACTION,
        IncidentState.EXPIRED,
    ]

    for state in terminal_states:
        incident = await crud.create_incident(test_session, f"test resolved_at for {state}")
        # Transition RECEIVED -> INVESTIGATING first to reach allowed paths if needed,
        # or setup transition dynamically
        if state == IncidentState.RESOLVED or state == IncidentState.ESCALATED:
            # Path: RECEIVED -> INVESTIGATING -> VERIFYING -> RESOLVED/ESCALATED
            await transition_incident(test_session, incident.id, IncidentState.INVESTIGATING)
            incident.state = IncidentState.VERIFYING.value
            await test_session.commit()
            await transition_incident(test_session, incident.id, state)
        elif state == IncidentState.CLOSED_NO_ACTION or state == IncidentState.EXPIRED:
            # Path: RECEIVED -> INVESTIGATING -> AWAITING_APPROVAL -> CLOSED_NO_ACTION/EXPIRED
            await transition_incident(test_session, incident.id, IncidentState.INVESTIGATING)
            await transition_incident(test_session, incident.id, IncidentState.AWAITING_APPROVAL)
            await transition_incident(test_session, incident.id, state)

        updated_incident = await crud.get_incident(test_session, incident.id)
        assert updated_incident is not None
        assert updated_incident.resolved_at is not None


async def test_non_terminal_states_dont_set_resolved_at(test_session: AsyncSession) -> None:
    """Transition to non-terminal states and verify resolved_at remains None."""
    incident = await crud.create_incident(test_session, "test non-terminal resolved_at")
    assert incident.resolved_at is None

    await transition_incident(test_session, incident.id, IncidentState.INVESTIGATING)
    updated_incident = await crud.get_incident(test_session, incident.id)
    assert updated_incident is not None
    assert updated_incident.resolved_at is None


async def test_investigating_self_loop(test_session: AsyncSession) -> None:
    """Test the INVESTIGATING self-loop (hypothesis refinement)."""
    incident = await crud.create_incident(test_session, "test self loop")
    await transition_incident(test_session, incident.id, IncidentState.INVESTIGATING)

    # Transition to self
    await transition_incident(
        test_session, incident.id, IncidentState.INVESTIGATING, reason="Refined hypothesis"
    )

    history = await crud.get_state_history(test_session, incident.id)
    # 1. RECEIVED (created)
    # 2. RECEIVED -> INVESTIGATING
    # 3. INVESTIGATING -> INVESTIGATING
    assert len(history) == 3
    assert history[2].from_state == IncidentState.INVESTIGATING.value
    assert history[2].to_state == IncidentState.INVESTIGATING.value
    assert history[2].reason == "Refined hypothesis"


async def test_append_only_audit_trail(test_session: AsyncSession) -> None:
    """Assert that state history is cleanly appended and never modified."""
    incident = await crud.create_incident(test_session, "test audit trail")

    await transition_incident(test_session, incident.id, IncidentState.INVESTIGATING)
    await transition_incident(test_session, incident.id, IncidentState.AWAITING_APPROVAL)
    await transition_incident(test_session, incident.id, IncidentState.CLOSED_NO_ACTION)

    history = await crud.get_state_history(test_session, incident.id)
    assert len(history) == 4
    states = [h.to_state for h in history]
    assert states == ["RECEIVED", "INVESTIGATING", "AWAITING_APPROVAL", "CLOSED_NO_ACTION"]


async def test_nonexistent_incident_raises(test_session: AsyncSession) -> None:
    """Attempt to transition a nonexistent incident to verify it raises ValueError."""
    with pytest.raises(ValueError, match=r"Incident 'nonexistent_id' not found\."):
        await transition_incident(test_session, "nonexistent_id", IncidentState.INVESTIGATING)
