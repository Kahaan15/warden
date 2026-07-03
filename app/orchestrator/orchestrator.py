"""Investigation orchestrator — drives the state machine end to end.

Week 3 deliverable. Calls Planner → Executor (loop) → Verifier → Reporter
in sequence, persisting state to SQLite after every transition (§8.5, §12.3).
"""

import json
import typing

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import crud
from app.observability.logging import get_logger
from app.orchestrator.executor import Executor
from app.orchestrator.state_machine import IncidentState, transition_incident
from app.tools.base import ToolResult
from app.tools.registry import ToolRegistry

logger = get_logger(__name__)


class Orchestrator:
    """Core state machine orchestrator that coordinates investigation phases."""

    def __init__(self, session: AsyncSession, registry: ToolRegistry) -> None:
        """Initialize the Orchestrator.

        Args:
            session: Async database session.
            registry: The tool registry.
        """
        self.session = session
        self.registry = registry
        self.executor = Executor(registry, session)
        self._incident_id: str | None = None
        self._current_state: IncidentState | None = None

    @property
    def incident_id(self) -> str | None:
        """Return the currently managed incident ID."""
        return self._incident_id

    @property
    def current_state(self) -> IncidentState | None:
        """Return the currently managed incident state."""
        return self._current_state

    async def create_investigation(
        self, goal: str, context: dict[str, typing.Any] | None = None
    ) -> str:
        """Create a new incident investigation in the RECEIVED state.

        Args:
            goal: The target objective of the SRE analysis.
            context: Additional caller context dictionary.

        Returns:
            The generated incident ID.
        """
        context_str = json.dumps(context) if context is not None else None
        incident = await crud.create_incident(self.session, goal, context_str)
        self._incident_id = incident.id
        self._current_state = IncidentState.RECEIVED
        return incident.id

    async def resume(self, incident_id: str) -> IncidentState:
        """Resume an investigation by reading the last known state from DB.

        Args:
            incident_id: Unique incident identifier.

        Returns:
            The loaded IncidentState.

        Raises:
            ValueError: If the incident doesn't exist in the database.
        """
        incident = await crud.get_incident(self.session, incident_id)
        if incident is None:
            raise ValueError(f"Incident '{incident_id}' not found.")

        self._incident_id = incident.id
        self._current_state = IncidentState(incident.state)
        logger.info(
            "orchestrator.resumed",
            incident_id=self._incident_id,
            state=self._current_state.value,
        )
        return self._current_state

    async def start_investigation(self) -> None:
        """Transition incident from RECEIVED to INVESTIGATING."""
        if self._incident_id is None:
            raise RuntimeError("No active incident. Call create_investigation or resume first.")

        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.INVESTIGATING,
            reason="Investigation started",
        )
        self._current_state = IncidentState.INVESTIGATING

    async def run_tool(self, tool_name: str, params_dict: dict[str, typing.Any]) -> ToolResult:
        """Run a read tool during the INVESTIGATING phase.

        Args:
            tool_name: The name of the tool.
            params_dict: The execution parameters.

        Returns:
            Standardized ToolResult.
        """
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.INVESTIGATING:
            raise ValueError("Can only run tools in INVESTIGATING state.")

        return await self.executor.execute_step(self._incident_id, tool_name, params_dict)

    async def propose_fix(
        self,
        tool_name: str,
        params: dict[str, typing.Any],
        blast_radius: str,
        rationale: str,
    ) -> None:
        """Propose a fix, transitioning state to AWAITING_APPROVAL.

        Args:
            tool_name: The target write tool name.
            params: Parameters for the write tool.
            blast_radius: Description of impact radius.
            rationale: Rationale behind this fix.
        """
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.INVESTIGATING:
            raise ValueError("Can only propose fix in INVESTIGATING state.")

        # Validate that the proposed tool exists and is a WRITE tool (§10.1)
        tool = self.registry.get(tool_name)
        from app.tools.base import ToolKind
        if tool.spec.kind != ToolKind.WRITE:
            raise ValueError(f"Proposed fix tool '{tool_name}' must be a WRITE tool.")

        reason = (
            f"Proposed fix: {tool_name} with params={params}. "
            f"Blast radius: {blast_radius}. Rationale: {rationale}"
        )
        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.AWAITING_APPROVAL,
            reason=reason,
        )
        self._current_state = IncidentState.AWAITING_APPROVAL

    async def approve(self) -> None:
        """Approve proposed fix, transitioning to EXECUTING_FIX."""
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.AWAITING_APPROVAL:
            raise ValueError("Incident is not awaiting approval.")

        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.EXECUTING_FIX,
            reason="Proposed fix approved",
        )
        self._current_state = IncidentState.EXECUTING_FIX

    async def reject(self) -> None:
        """Reject proposed fix, transitioning to CLOSED_NO_ACTION."""
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.AWAITING_APPROVAL:
            raise ValueError("Incident is not awaiting approval.")

        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.CLOSED_NO_ACTION,
            reason="Proposed fix rejected by user/operator",
        )
        self._current_state = IncidentState.CLOSED_NO_ACTION

    async def execute_fix(
        self, tool_name: str, params_dict: dict[str, typing.Any]
    ) -> ToolResult:
        """Execute the write tool (fix) and transition automatically to VERIFYING.

        Args:
            tool_name: The name of the write tool.
            params_dict: The execution parameters.

        Returns:
            The ToolResult.
        """
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.EXECUTING_FIX:
            raise ValueError("Incident is not in EXECUTING_FIX state.")

        # Execute write tool
        result = await self.executor.execute_step(self._incident_id, tool_name, params_dict)

        # Automatically transition to VERIFYING
        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.VERIFYING,
            reason=f"Executed fix: {tool_name}. Success={result.success}",
        )
        self._current_state = IncidentState.VERIFYING

        return result

    async def verify(self, passed: bool, evidence: list[str]) -> None:
        """Record verification outcome, transitioning to RESOLVED or back to INVESTIGATING.

        Args:
            passed: Whether the validation checks passed.
            evidence: Supporting observations list.
        """
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.VERIFYING:
            raise ValueError("Incident is not in VERIFYING state.")

        reason = f"Verification outcome: {'PASSED' if passed else 'FAILED'}. Evidence: {evidence}"

        if passed:
            await transition_incident(
                self.session,
                self._incident_id,
                IncidentState.RESOLVED,
                reason=reason,
            )
            self._current_state = IncidentState.RESOLVED
        else:
            await transition_incident(
                self.session,
                self._incident_id,
                IncidentState.INVESTIGATING,
                reason=reason,
            )
            self._current_state = IncidentState.INVESTIGATING

    async def escalate(self, reason: str) -> None:
        """Escalate the incident, transitioning to ESCALATED.

        Args:
            reason: Explanation for escalation.
        """
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state not in (IncidentState.INVESTIGATING, IncidentState.VERIFYING):
            raise ValueError("Can only escalate from INVESTIGATING or VERIFYING states.")

        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.ESCALATED,
            reason=f"Escalated: {reason}",
        )
        self._current_state = IncidentState.ESCALATED
