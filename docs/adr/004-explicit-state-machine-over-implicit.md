# ADR 004: Explicit State Machine Validation Table

## Status
Accepted

## Context
Warden drives incidents through various execution phases (e.g. RECEIVED, INVESTIGATING, AWAITING_APPROVAL, EXECUTING_FIX, VERIFYING, and terminal states like RESOLVED or ESCALATED). 
We need to ensure that:
1. Invalid state transitions (such as transitioning from `RECEIVED` directly to `RESOLVED`, or from `RESOLVED` back to `INVESTIGATING`) are completely prevented.
2. The state history remains immutable and auditable.
3. The transition graph is easy to inspect, debug, and verify against system design requirements (§12.1).

We evaluated implicit state management (e.g., setting string values on models directly throughout the codebase) versus an explicit transition lookup graph checked by a single transition function.

## Decision
We chose to implement an explicit `IncidentState` enum and a strict transition verification graph (`TRANSITIONS: dict[IncidentState, set[IncidentState]]`) inside `app/orchestrator/state_machine.py`. All state modifications must go through `transition_incident()`.

## Consequences
- **Security & Integrity**: Illegal state transitions raise `IllegalStateTransitionError` and fail immediately. This prevents logical bypasses of safety features, such as skipped human approval gates.
- **Audit Logging**: Because state transitions are centralized through `transition_incident()`, every transition is reliably appended to the `state_transitions` table, building a solid audit log (§12.3).
- **Testability**: The state machine rules are decoupled from other business logic, allowing us to unit test the state machine transitions in isolation with near-100% test coverage.
- **Transparency**: The transitions graph is defined as a static mapping at the top of `state_machine.py`, making the design readable and auditable for SREs and reviewers.
