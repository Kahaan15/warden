"""Investigation orchestrator — drives the state machine end to end.

Week 3 deliverable. Calls Planner → Executor (loop) → Verifier → Reporter
in sequence, persisting state to SQLite after every transition (§8.5, §12.3).
"""

import dataclasses
import json
import typing

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.planner.planner import PlannerAgent
from app.agents.reporter.reporter import ReporterAgent
from app.agents.verifier.verifier import VerifierAgent
from app.config import get_settings
from app.db import crud
from app.db.models import Approval
from app.memory.retrieval import (
    format_memory_context,
    retrieve_similar_incidents,
    store_incident_memory,
)
from app.observability.logging import bind_incident_context, get_logger
from app.observability.metrics import (
    WARDEN_INCIDENTS_TOTAL,
    WARDEN_INVESTIGATION_DURATION_SECONDS,
    WARDEN_VERIFICATIONS_TOTAL,
)
from app.orchestrator.executor import Executor
from app.orchestrator.state_machine import IncidentState, transition_incident
from app.security import approval
from app.tools.base import ToolKind, ToolResult
from app.tools.registry import ToolRegistry

logger = get_logger(__name__)


@dataclasses.dataclass(frozen=True)
class FixOutcome:
    """The result of approving, executing and verifying one proposed fix."""

    tool_name: str
    execution_success: bool
    execution_error: str | None
    verification_passed: bool
    verification_evidence: list[str]
    explanation: str
    state: IncidentState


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
        bind_incident_context(incident.id)

        # Record Prometheus metric for incident creation
        WARDEN_INCIDENTS_TOTAL.labels(state=IncidentState.RECEIVED.value).inc()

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
        # Every completed verification leaves VERIFYING exactly once, so the
        # state history is the attempt counter. Reading it here means the fix
        # attempt limit holds across API requests and process restarts.
        self.verification_attempts = await crud.count_transitions_from(
            self.session, incident.id, IncidentState.VERIFYING.value
        )
        bind_incident_context(incident.id)
        logger.info(
            "orchestrator.resumed",
            incident_id=self._incident_id,
            state=self._current_state.value,
            verification_attempts=self.verification_attempts,
        )
        return self._current_state

    async def start_investigation(self) -> None:
        """Transition incident from RECEIVED to INVESTIGATING."""
        if self._incident_id is None:
            raise RuntimeError("No active incident. Call create_investigation or resume first.")

        reason = (
            "Investigation resumed"
            if self._current_state == IncidentState.INVESTIGATING
            else "Investigation started"
        )
        await transition_incident(
            self.session,
            self._incident_id,
            IncidentState.INVESTIGATING,
            reason=reason,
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
        if tool.spec.kind != ToolKind.WRITE:
            raise ValueError(f"Proposed fix tool '{tool_name}' must be a WRITE tool.")

        # Issue approval token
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
        approval_rec = await crud.get_approval(self.session, approval_token)
        if not approval_rec or approval_rec.incident_id != self._incident_id:
            raise ValueError(
                f"Approval token '{approval_token}' is not associated with "
                f"incident '{self._incident_id}'."
            )

        # Validate and consume it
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
        approval_rec = await crud.get_approval(self.session, approval_token)
        if not approval_rec or approval_rec.incident_id != self._incident_id:
            raise ValueError(
                f"Approval token '{approval_token}' is not associated with "
                f"incident '{self._incident_id}'."
            )

        # Mark token as rejected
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

    async def verify(
        self, passed: bool, evidence: list[str], explanation: str | None = None
    ) -> None:
        """Record verification outcome, transitioning to RESOLVED or back to INVESTIGATING.

        Args:
            passed: Whether the validation checks passed.
            evidence: Supporting observations list.
            explanation: The Verifier's reasoning, recorded in the state history.
        """
        if self._incident_id is None:
            raise RuntimeError("No active incident.")
        if self._current_state != IncidentState.VERIFYING:
            raise ValueError("Incident is not in VERIFYING state.")

        reason = f"Verification outcome: {'PASSED' if passed else 'FAILED'}. Evidence: {evidence}"
        if explanation:
            # The state history is the audit trail, and the loop-back context the
            # next investigation receives: it must say *why*, not only the verdict.
            reason += f". Explanation: {explanation}"

        # Record verification outcome in Prometheus
        outcome_str = "pass" if passed else "fail"
        WARDEN_VERIFICATIONS_TOTAL.labels(outcome=outcome_str).inc()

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

        settings = get_settings()

        # Find approval record to get outcome parameters
        approval_rec = await crud.get_pending_approval(self.session, self._incident_id)
        if not approval_rec:
            # Fallback to latest decided approval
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
                json.loads(approval_rec.params_json) if approval_rec.params_json else {}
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
                try:
                    result = await self.executor.execute_step(
                        self._incident_id, step.tool_name, step.params
                    )
                    tool_call_id = result.data.get("tool_call_id", f"tc_ver_{step_count}")
                    result_data, success = result.data, result.success
                except Exception as e:
                    # A diagnostic that cannot run (call budget spent, bad
                    # params) is evidence too. Hand it to the Verifier rather
                    # than abandoning the verification half-done.
                    logger.warning(
                        "orchestrator.verification_step_failed",
                        tool=step.tool_name,
                        error=str(e),
                    )
                    tool_call_id = f"tc_ver_error_{step_count}"
                    result_data, success = {"error": str(e)}, False

                # Release SQLite's write lock before the slow model call, so
                # other incidents can write while this one waits on the model.
                await self.session.commit()

                verifier_response, message_history = await verifier.refine_verification(
                    tool_name=step.tool_name,
                    tool_call_id=tool_call_id,
                    params=step.params,
                    result_data=result_data,
                    success=success,
                    message_history=message_history,
                )
                step_count += 1
            else:
                break

        # The step budget ran out before a verdict: require one, on the evidence
        # gathered. Running out of steps is not evidence the fix failed.
        if verifier_response.action != "complete" or verifier_response.outcome is None:
            try:
                verifier_response, message_history = await verifier.force_verdict(
                    steps_used=step_count, message_history=message_history
                )
            except Exception as e:
                logger.warning("orchestrator.verdict_not_reached", error=str(e))
            if verifier_response.action == "complete" and verifier_response.outcome:
                passed = bool(verifier_response.outcome.passed)
                evidence = verifier_response.outcome.evidence
                explanation = verifier_response.outcome.explanation
            else:
                explanation = (
                    f"Verifier reached no verdict within {step_count} diagnostic steps; "
                    f"treated as not verified."
                )

        # Bound the fix → verify cycle so a fix that never works cannot loop
        # back forever. The count was loaded from the state history in resume().
        self.verification_attempts += 1

        logger.info(
            "orchestrator.verification_completed",
            incident_id=self._incident_id,
            passed=passed,
            attempts=self.verification_attempts,
            max_attempts=settings.max_fix_attempts,
        )

        if not passed and self.verification_attempts >= settings.max_fix_attempts:
            # If verification failed and we exceeded attempts limit, escalate!
            reason = (
                f"Verification failed after {self.verification_attempts} "
                f"attempts. Escalating. Last explanation: {explanation}"
            )
            await self.escalate(reason)
            return passed, evidence, explanation

        await self.verify(passed=passed, evidence=evidence, explanation=explanation)
        return passed, evidence, explanation

    async def approve_and_execute(self, approval_token: str) -> FixOutcome:
        """Approve a proposed fix, run it, and verify it — with durable boundaries.

        The write tool changes the real world, so its record must outlive
        whatever happens next. The approval decision, the write tool call and
        the move to VERIFYING are committed *before* verification starts.
        Verification calls a model and can fail in ways nothing here controls;
        if it does, the incident escalates with the reason recorded (§12.2)
        rather than rolling back, which would erase the audit row for an action
        that already happened and leave the token looking unused.

        Args:
            approval_token: The token the operator approved.

        Returns:
            What ran, whether verification passed, and the resulting state.

        Raises:
            ValueError: If the incident is not awaiting approval or the token
                does not belong to it. Nothing has executed in that case.
        """
        if self._incident_id is None:
            raise RuntimeError("No active incident.")

        approval_rec = await crud.get_approval(self.session, approval_token)
        if approval_rec is None or approval_rec.incident_id != self._incident_id:
            raise ValueError(
                f"Approval token '{approval_token}' is not associated with "
                f"incident '{self._incident_id}'."
            )
        tool_name = approval_rec.tool_name
        params = json.loads(approval_rec.params_json)

        await self.approve(approval_token)
        result = await self.execute_fix(tool_name, params, approval_token=approval_token)
        await self.session.commit()

        try:
            passed, evidence, explanation = await self.run_verification_loop()
        except Exception as e:
            logger.error(
                "orchestrator.verification_failed_to_run",
                incident_id=self._incident_id,
                error=str(e),
                error_type=type(e).__name__,
            )
            await self.session.rollback()
            await self.resume(self._incident_id)
            explanation = f"Verification could not complete: {type(e).__name__}: {e}"
            passed, evidence = False, [explanation]
            if self._current_state == IncidentState.VERIFYING:
                await self.escalate(explanation)

        await self.session.commit()
        return FixOutcome(
            tool_name=tool_name,
            execution_success=result.success,
            execution_error=result.error,
            verification_passed=passed,
            verification_evidence=evidence,
            explanation=explanation,
            state=self._current_state or IncidentState.VERIFYING,
        )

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

    async def _prior_fix_attempts(self) -> list[dict[str, typing.Any]]:
        """Summarise fixes already executed for this incident and how they verified.

        Returns:
            One entry per executed fix, in order, each with the tool, its
            parameters, the outcome it promised, and the verification verdict.
        """
        if self._incident_id is None:
            return []
        approvals = (
            (
                await self.session.execute(
                    select(Approval)
                    .where(
                        Approval.incident_id == self._incident_id,
                        Approval.decision == "approved",
                    )
                    .order_by(Approval.issued_at)
                )
            )
            .scalars()
            .all()
        )
        verdicts = [
            t.reason or ""
            for t in await crud.get_state_history(self.session, self._incident_id)
            if t.from_state == IncidentState.VERIFYING.value
        ]
        return [
            {
                "tool_name": a.tool_name,
                "params": json.loads(a.params_json),
                "expected_outcome": a.expected_outcome,
                "verification": verdicts[i] if i < len(verdicts) else "not verified",
            }
            for i, a in enumerate(approvals)
        ]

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
            settings = get_settings()

            # Retrieve transitions, tool calls, hypotheses
            transitions = list(await crud.get_state_history(self.session, self._incident_id))
            tool_calls = list(await crud.get_tool_call_history(self.session, self._incident_id))
            hypotheses = list(await crud.get_hypothesis_history(self.session, self._incident_id))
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

            # Record investigation duration in Prometheus
            WARDEN_INVESTIGATION_DURATION_SECONDS.observe(duration_ms / 1000.0)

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
        incident_id: str | None = None,
    ) -> IncidentState:
        """Run the investigation loop, escalating rather than crashing on agent failure.

        §12.2 makes ESCALATED a first-class terminal state precisely so the
        system has somewhere to go when it cannot proceed. An agent that cannot
        produce usable output — a model exhausting its structured-output
        retries, a provider timing out — is that situation, so it hands off to a
        human with the reason recorded, instead of propagating an exception and
        leaving the incident stranded mid-flight.

        Args:
            goal: The user's stated problem.
            context: Optional caller-supplied context.
            memory_context: Optional formatted past incident memory.
            incident_id: Optional existing incident ID to resume.

        Returns:
            The final IncidentState.
        """
        try:
            return await self._investigate_inner(goal, context, memory_context, incident_id)
        except Exception as e:
            logger.error(
                "orchestrator.investigation_failed",
                incident_id=self._incident_id,
                error=str(e),
                error_type=type(e).__name__,
            )
            if self._incident_id is None:
                raise
            if self._current_state in (IncidentState.INVESTIGATING, IncidentState.VERIFYING):
                await self.escalate(f"Investigation could not continue: {type(e).__name__}: {e}")
                await self.session.commit()
                return self._current_state
            raise

    async def _investigate_inner(
        self,
        goal: str,
        context: dict[str, typing.Any] | None = None,
        memory_context: str | None = None,
        incident_id: str | None = None,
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
            incident_id: Optional existing incident ID to resume.

        Returns:
            The final IncidentState after the investigation loop.
        """
        settings = get_settings()

        # 1. Create incident or resume, and transition to INVESTIGATING
        if incident_id is None:
            incident_id = await self.create_investigation(goal, context)
        else:
            await self.resume(incident_id)
            # After a failed verification the Planner starts a fresh
            # conversation, so tell it what was already tried — otherwise it
            # will rediscover and re-propose the fix that just failed.
            prior = await self._prior_fix_attempts()
            if prior:
                context = {**(context or {}), "previous_fix_attempts": prior}
        await self.start_investigation()
        await self.session.commit()

        # 2. Initialize the Planner agent
        planner = PlannerAgent(
            model=settings.llm_model,
            registry=self.registry,
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout,
        )

        # 3. Get the initial plan
        if memory_context is None:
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

        # A Planner turn that matches none of the branches below makes no
        # progress. Left unguarded that spins the loop at full speed without
        # ever calling the model again or incrementing step_count — an
        # unbounded hang rather than a bounded investigation.
        stalled_turns = 0
        max_stalled_turns = 2

        # 4. Investigation loop
        while step_count < settings.max_investigation_steps:
            # A turn is actionable only if it carries the payload its action
            # promises. Anything else matches no branch below, so without this
            # guard the loop would spin without calling a tool, calling the
            # model, or incrementing step_count.
            actionable = (
                planner_response.action == "escalate"
                or (
                    planner_response.action == "propose_fix"
                    and planner_response.proposed_fix is not None
                )
                or (
                    planner_response.action == "investigate"
                    and planner_response.investigation_plan is not None
                )
            )

            if not actionable:
                stalled_turns += 1
                step_count += 1
                logger.warning(
                    "orchestrator.planner_turn_not_actionable",
                    incident_id=incident_id,
                    action=planner_response.action,
                    stalled_turns=stalled_turns,
                )
                if stalled_turns > max_stalled_turns:
                    await self.escalate(
                        f"Planner produced no actionable turn on "
                        f"{stalled_turns} consecutive attempts."
                    )
                    await self.session.commit()
                    return self._current_state  # type: ignore[return-value]

                # Ask it to commit rather than spinning on an empty turn.
                planner_response, message_history = await planner.force_decision(
                    confidence=0.0,
                    threshold=settings.confidence_threshold,
                    message_history=message_history,
                )
                await self.session.commit()
                continue

            stalled_turns = 0

            # Handle escalation
            if planner_response.action == "escalate":
                reason = planner_response.escalation_reason or "Plan exhausted"
                await self.escalate(reason)
                await self.session.commit()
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
                await self.session.commit()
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
                        await self.session.commit()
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
                        # Same rule as the success path: a changed decision
                        # supersedes the rest of the old plan.
                        if planner_response.action != "investigate":
                            break
                        continue

                    # The Executor stamps the audit row's ID onto the result.
                    last_tc_id = str(result.data.get("tool_call_id", f"tc_{step_count}"))

                    # Persist the tool call before the slow model call. Holding
                    # the transaction open across it kept SQLite's single write
                    # lock for minutes, blocking every other incident's writes.
                    await self.session.commit()

                    # Feed observation back to the Planner
                    planner_response, message_history = await planner.refine(
                        tool_name=step.tool_name,
                        tool_call_id=last_tc_id,
                        params=step.params,
                        result_data=result.data,
                        success=result.success,
                        message_history=message_history,
                    )
                    await self.session.commit()

                    # Check if the Planner changed its action mid-plan
                    if planner_response.action != "investigate":
                        break

                    # Confidence policy is the system's call, not the model's
                    # (§1.2). Once the hypothesis clears the threshold, force a
                    # commit instead of letting it investigate to the step limit.
                    current_plan = planner_response.investigation_plan
                    if (
                        current_plan is not None
                        and current_plan.hypothesis.confidence >= settings.confidence_threshold
                    ):
                        planner_response, message_history = await planner.force_decision(
                            confidence=current_plan.hypothesis.confidence,
                            threshold=settings.confidence_threshold,
                            message_history=message_history,
                        )
                        await self.session.commit()
                        # Always leave the current plan behind: continuing to
                        # execute stale steps would ignore the decision we just
                        # forced. The outer loop re-dispatches on the new response.
                        break

        # Step limit exceeded — escalate
        if self._current_state == IncidentState.INVESTIGATING:
            await self.escalate(
                f"Investigation step limit ({settings.max_investigation_steps}) "
                f"exceeded without reaching sufficient confidence."
            )
            await self.session.commit()

        return self._current_state  # type: ignore[return-value]
