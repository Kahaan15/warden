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

    async def investigate(
        self,
        goal: str,
        context: dict[str, typing.Any] | None = None,
        memory_context: str | None = None,
    ) -> IncidentState:
        """Run the full autonomous investigation loop.

        This is the main Week 4 entry point. Creates an incident,
        transitions to INVESTIGATING, then loops:
            Planner → Executor → observe → Planner (refine) → ...
        until the Planner proposes a fix, escalates, or the step limit is hit.

        Args:
            goal: The user's stated problem.
            context: Optional caller-supplied context.
            memory_context: Optional formatted past incident memory.

        Returns:
            The final IncidentState after the investigation loop.
        """
        from app.agents.planner.planner import PlannerAgent
        from app.config import get_settings

        settings = get_settings()

        # 1. Create incident and transition to INVESTIGATING
        incident_id = await self.create_investigation(goal, context)
        await self.start_investigation()

        # 2. Initialize the Planner agent
        planner = PlannerAgent(
            model=settings.llm_model,
            registry=self.registry,
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout,
        )

        # 3. Get the initial plan
        planner_response, message_history = await planner.create_initial_plan(
            goal=goal,
            context=context,
            memory_context=memory_context,
        )

        step_count = 0

        # 4. Investigation loop
        while step_count < settings.max_investigation_steps:

            # Handle escalation
            if planner_response.action == "escalate":
                reason = planner_response.escalation_reason or "Plan exhausted"
                await self.escalate(reason)
                return self._current_state  # type: ignore[return-value]

            # Handle fix proposal
            if planner_response.action == "propose_fix" and planner_response.proposed_fix:
                fix = planner_response.proposed_fix

                # Persist the final hypothesis
                await crud.create_hypothesis(
                    self.session,
                    incident_id,
                    summary=fix.hypothesis.summary,
                    confidence=fix.hypothesis.confidence,
                    supporting_evidence=fix.hypothesis.supporting_evidence,
                    contradicting_evidence=fix.hypothesis.contradicting_evidence,
                )

                # Propose the fix (transitions to AWAITING_APPROVAL)
                await self.propose_fix(
                    tool_name=fix.tool_name,
                    params=fix.params,
                    blast_radius=fix.blast_radius,
                    rationale=fix.rationale,
                )
                return self._current_state  # type: ignore[return-value]

            # Handle investigation steps
            if planner_response.action == "investigate" and planner_response.investigation_plan:
                plan = planner_response.investigation_plan

                # Persist the hypothesis snapshot
                await crud.create_hypothesis(
                    self.session,
                    incident_id,
                    summary=plan.hypothesis.summary,
                    confidence=plan.hypothesis.confidence,
                    supporting_evidence=plan.hypothesis.supporting_evidence,
                    contradicting_evidence=plan.hypothesis.contradicting_evidence,
                )

                # Execute each step in the plan
                for step in plan.next_steps:
                    if step_count >= settings.max_investigation_steps:
                        break

                    step_count += 1

                    try:
                        result = await self.run_tool(step.tool_name, step.params)
                    except Exception as e:
                        logger.warning(
                            "orchestrator.tool_step_failed",
                            tool=step.tool_name,
                            error=str(e),
                        )
                        # Feed the error back to the Planner as an observation
                        result_data = {"error": str(e)}
                        planner_response, message_history = await planner.refine(
                            tool_name=step.tool_name,
                            tool_call_id=f"tc_error_{step_count}",
                            params=step.params,
                            result_data=result_data,
                            success=False,
                            message_history=message_history,
                        )
                        continue

                    # Get the last tool_call_id from the executor's audit log
                    tool_calls = await crud.get_tool_call_history(
                        self.session, incident_id
                    )
                    last_tc_id = tool_calls[-1].id if tool_calls else f"tc_{step_count}"

                    # Feed observation back to the Planner
                    planner_response, message_history = await planner.refine(
                        tool_name=step.tool_name,
                        tool_call_id=last_tc_id,
                        params=step.params,
                        result_data=result.data,
                        success=result.success,
                        message_history=message_history,
                    )

                    # Check if the Planner changed its action mid-plan
                    if planner_response.action != "investigate":
                        break

        # Step limit exceeded — escalate
        if self._current_state == IncidentState.INVESTIGATING:
            await self.escalate(
                f"Investigation step limit ({settings.max_investigation_steps}) "
                f"exceeded without reaching sufficient confidence."
            )

        return self._current_state  # type: ignore[return-value]
