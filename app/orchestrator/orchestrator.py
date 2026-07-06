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
        self.verification_attempts = 0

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
        expected_outcome: str | None = None,
    ) -> str:
        """Propose a fix, transitioning state to AWAITING_APPROVAL.

        Args:
            tool_name: The target write tool name.
            params: Parameters for the write tool.
            blast_radius: Description of impact radius.
            rationale: Rationale behind this fix.
            expected_outcome: Description of expected outcome after fix is applied.

        Returns:
            The generated approval token.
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

        # Issue approval token
        from app.security import approval
        token = await approval.issue_token(
            session=self.session,
            incident_id=self._incident_id,
            tool_name=tool_name,
            params=params,
            expected_outcome=expected_outcome,
        )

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
        return token

    async def approve(self, approval_token: str) -> None:
        """Approve proposed fix, transitioning to EXECUTING_FIX."""
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.AWAITING_APPROVAL:
            raise ValueError("Incident is not awaiting approval.")

        # Find the approval record
        from app.db import crud
        approval_rec = await crud.get_approval(self.session, approval_token)
        if not approval_rec or approval_rec.incident_id != self._incident_id:
            raise ValueError(
                f"Approval token '{approval_token}' is not associated with "
                f"incident '{self._incident_id}'."
            )

        # Validate and consume it
        from app.security import approval
        params = json.loads(approval_rec.params_json)
        valid = await approval.validate_and_consume_token(
            session=self.session,
            token=approval_token,
            tool_name=approval_rec.tool_name,
            params=params,
        )
        if not valid:
            raise ValueError(
                "Approval token validation failed (expired, invalid scope, or already used)."
            )

        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.EXECUTING_FIX,
            reason=f"Proposed fix approved (token: {approval_token})",
        )
        self._current_state = IncidentState.EXECUTING_FIX

    async def reject(self, approval_token: str) -> None:
        """Reject proposed fix, transitioning to CLOSED_NO_ACTION."""
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.AWAITING_APPROVAL:
            raise ValueError("Incident is not awaiting approval.")

        # Find the approval record
        from app.db import crud
        approval_rec = await crud.get_approval(self.session, approval_token)
        if not approval_rec or approval_rec.incident_id != self._incident_id:
            raise ValueError(
                f"Approval token '{approval_token}' is not associated with "
                f"incident '{self._incident_id}'."
            )

        # Mark token as rejected
        from app.security import approval
        await approval.reject_token(self.session, approval_token)

        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.CLOSED_NO_ACTION,
            reason=f"Proposed fix rejected by user/operator (token: {approval_token})",
        )
        self._current_state = IncidentState.CLOSED_NO_ACTION
        await self._generate_report_and_memory(
            final_state=IncidentState.CLOSED_NO_ACTION,
            verification_passed=None,
            verification_evidence=None,
        )

    async def execute_fix(
        self,
        tool_name: str,
        params_dict: dict[str, typing.Any],
        approval_token: str | None = None,
    ) -> ToolResult:
        """Execute the write tool (fix) and transition automatically to VERIFYING.

        Args:
            tool_name: The name of the write tool.
            params_dict: The execution parameters.
            approval_token: The consumed approval token.

        Returns:
            The ToolResult.
        """
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.EXECUTING_FIX:
            raise ValueError("Incident is not in EXECUTING_FIX state.")

        # Execute write tool
        result = await self.executor.execute_step(
            self._incident_id, tool_name, params_dict, approval_token=approval_token
        )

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
            await self._generate_report_and_memory(
                final_state=IncidentState.RESOLVED,
                verification_passed=True,
                verification_evidence=evidence,
            )
        else:
            await transition_incident(
                self.session,
                self._incident_id,
                IncidentState.INVESTIGATING,
                reason=reason,
            )
            self._current_state = IncidentState.INVESTIGATING

    async def run_verification_loop(self) -> tuple[bool, list[str], str]:
        """Drive the automated Verifier Agent loop to check if the fix worked."""
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.VERIFYING:
            raise ValueError("Incident is not in VERIFYING state.")

        from sqlalchemy import select

        from app.agents.verifier.verifier import VerifierAgent
        from app.config import get_settings

        settings = get_settings()

        # Find approval record to get outcome parameters
        approval_rec = await crud.get_pending_approval(self.session, self._incident_id)
        if not approval_rec:
            # Fallback to latest decided approval
            from app.db.models import Approval
            stmt = (
                select(Approval)
                .where(Approval.incident_id == self._incident_id)
                .order_by(Approval.issued_at.desc())
                .limit(1)
            )
            res = await self.session.execute(stmt)
            approval_rec = res.scalar_one_or_none()

        expected_outcome = "target services are healthy"
        proposed_tool = "restart_container"
        proposed_params: dict[str, typing.Any] = {}
        if approval_rec:
            expected_outcome = approval_rec.expected_outcome or expected_outcome
            proposed_tool = approval_rec.tool_name
            proposed_params = (
                json.loads(approval_rec.params_json)
                if approval_rec.params_json
                else {}
            )

        # Load incident goal
        incident = await crud.get_incident(self.session, self._incident_id)
        goal = incident.goal if incident else "Verify target stack recovery"

        verifier = VerifierAgent(
            model=settings.llm_model,
            registry=self.registry,
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout,
        )

        logger.info(
            "orchestrator.verification_started",
            incident_id=self._incident_id,
            expected_outcome=expected_outcome,
        )

        verifier_response, message_history = await verifier.start_verification(
            goal=goal,
            tool_name=proposed_tool,
            params=proposed_params,
            expected_outcome=expected_outcome,
        )

        step_count = 0
        max_steps = 3
        passed = False
        evidence = []
        explanation = "Verification incomplete"

        while step_count < max_steps:
            if verifier_response.action == "complete" and verifier_response.outcome:
                passed = bool(verifier_response.outcome.passed)
                evidence = verifier_response.outcome.evidence
                explanation = verifier_response.outcome.explanation
                break

            if verifier_response.action == "investigate" and verifier_response.next_steps:
                # Run the diagnostic step tool call
                step = verifier_response.next_steps[0]
                result = await self.executor.execute_step(
                    self._incident_id, step.tool_name, step.params
                )

                verifier_response, message_history = await verifier.refine_verification(
                    tool_name=step.tool_name,
                    tool_call_id=result.data.get("tool_call_id", f"tc_ver_{step_count}"),
                    params=step.params,
                    result_data=result.data,
                    success=result.success,
                    message_history=message_history,
                )
                step_count += 1
            else:
                break

        # Safety retry check to prevent infinite loop-backs
        self.verification_attempts += 1
        # Warden can attempt to resolve and verify up to 3 times (1 initial + 2 loop-backs)
        max_attempts = 2

        logger.info(
            "orchestrator.verification_completed",
            incident_id=self._incident_id,
            passed=passed,
            attempts=self.verification_attempts,
        )

        if not passed and self.verification_attempts > max_attempts:
            # If verification failed and we exceeded attempts limit, escalate!
            reason = (
                f"Verification failed after {self.verification_attempts} "
                f"attempts. Escalating. Last explanation: {explanation}"
            )
            await self.escalate(reason)
            return passed, evidence, explanation

        await self.verify(passed=passed, evidence=evidence)
        return passed, evidence, explanation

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
        await self._generate_report_and_memory(
            final_state=IncidentState.ESCALATED,
            verification_passed=False,
            verification_evidence=[reason],
        )

    async def _generate_report_and_memory(
        self,
        final_state: IncidentState,
        verification_passed: bool | None = None,
        verification_evidence: list[str] | None = None,
    ) -> None:
        """Generate incident report and memory when entering a terminal state."""
        if self._incident_id is None:
            return

        try:
            from app.db import crud
            from app.agents.reporter.reporter import ReporterAgent
            from app.memory.retrieval import store_incident_memory
            from app.config import get_settings

            settings = get_settings()

            # Retrieve transitions, tool calls, hypotheses
            transitions = list(
                await crud.get_state_history(self.session, self._incident_id)
            )
            tool_calls = list(
                await crud.get_tool_call_history(self.session, self._incident_id)
            )
            hypotheses = list(
                await crud.get_hypothesis_history(self.session, self._incident_id)
            )
            incident = await crud.get_incident(self.session, self._incident_id)

            if not incident:
                return

            # Compute duration
            import datetime
            from datetime import UTC
            created = datetime.datetime.fromisoformat(incident.created_at)
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            now = datetime.datetime.now(UTC)
            duration_ms = int((now - created).total_seconds() * 1000)

            # Run ReporterAgent
            reporter = ReporterAgent(
                model=settings.llm_model,
                base_url=settings.llm_base_url,
                timeout=settings.llm_timeout,
            )

            report_resp = await reporter.generate_report(
                incident_id=self._incident_id,
                goal=incident.goal,
                final_state=final_state.value,
                transitions=transitions,
                tool_calls=tool_calls,
                hypotheses=hypotheses,
                duration_ms=duration_ms,
                verification_passed=verification_passed,
                verification_evidence=verification_evidence,
            )

            # Persist report in database
            await crud.create_report(
                session=self.session,
                incident_id=self._incident_id,
                markdown=report_resp.markdown,
                json_summary=json.dumps(report_resp.json_summary.model_dump()),
            )

            # Save episodic memory
            await store_incident_memory(
                session=self.session,
                incident_id=self._incident_id,
                summary=report_resp.json_summary.root_cause,
                goal=incident.goal,
                settings=settings,
            )

        except Exception as e:
            logger.error(
                "orchestrator.terminal_reporting_failed",
                incident_id=self._incident_id,
                error=str(e),
            )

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
        if memory_context is None:
            from app.memory.retrieval import retrieve_similar_incidents, format_memory_context
            memories = await retrieve_similar_incidents(
                session=self.session,
                goal=goal,
                settings=settings,
            )
            memory_context = format_memory_context(memories)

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
                    expected_outcome=fix.expected_outcome,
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
