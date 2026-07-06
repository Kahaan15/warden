"""Reporter agent wrapper (§8.4, Week 7 deliverable).

LLM-powered agent that takes the complete incident trace and generates
a structured postmortem report.
"""

from __future__ import annotations

import json
import typing

from pydantic_ai import Agent
from pydantic_ai.settings import ModelSettings

from app.agents.planner.planner import create_model
from app.agents.reporter.prompts import REPORTER_SYSTEM_PROMPT
from app.agents.reporter.schemas import ReporterResponse, ReporterSummary
from app.observability.logging import get_logger

if typing.TYPE_CHECKING:
    from pydantic_ai.models import Model

    from app.db.models import Hypothesis, StateTransition, ToolCall

logger = get_logger(__name__)


class ReporterAgent:
    """Reporter agent generates formatted markdown postmortems and structured JSON summaries."""

    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        timeout: int = 120,
    ) -> None:
        """Initialize the ReporterAgent.

        Args:
            model: PydanticAI model identifier.
            base_url: Optional base URL override for the LLM provider.
            timeout: Request timeout in seconds.
        """
        model_instance: Model | str = create_model(model, base_url)
        model_settings = ModelSettings(timeout=timeout)

        self.agent = Agent(
            model=model_instance,
            output_type=ReporterResponse,
            system_prompt=REPORTER_SYSTEM_PROMPT,
            retries=2,
            model_settings=model_settings,
        )

        logger.info("reporter.initialized", model=model)

    async def generate_report(
        self,
        incident_id: str,
        goal: str,
        final_state: str,
        transitions: list[StateTransition],
        tool_calls: list[ToolCall],
        hypotheses: list[Hypothesis],
        duration_ms: int,
        verification_passed: bool | None = None,
        verification_evidence: list[str] | None = None,
    ) -> ReporterResponse:
        """Compile SRE incident trace history and run the Reporter Agent to generate
        postmortem report.

        Returns:
            ReporterResponse containing markdown report and JSON summary.
        """
        # Format transitions text
        trans_lines = []
        for t in transitions:
            trans_lines.append(
                f"- Transition: {t.from_state or 'START'} -> {t.to_state} | "
                f"Reason: {t.reason or 'none'} | Time: {t.transitioned_at}"
            )
        transitions_text = "\n".join(trans_lines)

        # Format hypotheses text
        hyp_lines = []
        for idx, h in enumerate(hypotheses, 1):
            hyp_lines.append(
                f"- Hypothesis #{idx}: {h.summary} | Confidence: {h.confidence:.2f} | "
                f"Supporting Evidence: {h.supporting_evidence_json or '[]'} | "
                f"Contradicting Evidence: {h.contradicting_evidence_json or '[]'} | "
                f"Time: {h.created_at}"
            )
        hypotheses_text = "\n".join(hyp_lines)

        # Format tool calls text
        tc_lines = []
        for tc in tool_calls:
            tc_lines.append(
                f"- Tool Call ID: {tc.id} | Name: {tc.tool_name} | Kind: {tc.kind} | "
                f"Success: {tc.success == 1} | Params: {tc.params_json} | "
                f"Result: {tc.result_json or 'none'} | "
                f"Approval Token: {tc.approval_token or 'none'} | Time: {tc.started_at}"
            )
        tool_calls_text = "\n".join(tc_lines)

        # Format verification text
        ver_text = (
            f"Verification Passed: {verification_passed}\n"
            f"Verification Evidence: {json.dumps(verification_evidence or [])}"
        )

        trace_logs = (
            f"=== STATE TRANSITIONS ===\n{transitions_text}\n\n"
            f"=== HYPOTHESES HISTORY ===\n{hypotheses_text}\n\n"
            f"=== TOOL CALLS HISTORY ===\n{tool_calls_text}\n\n"
            f"=== VERIFICATION OUTCOME ===\n{ver_text}"
        )

        duration_sec = duration_ms / 1000.0
        duration_desc = f"{duration_sec:.1f} seconds ({duration_ms} ms)"

        prompt = REPORTER_SYSTEM_PROMPT.format(
            goal=goal,
            incident_id=incident_id,
            final_state=final_state,
            duration=duration_desc,
            trace_logs=trace_logs,
        )

        try:
            result = await self.agent.run(prompt)
            output = result.output

            # Add fallback overrides if LLM misses incident_id/goal
            output.json_summary.incident_id = incident_id
            output.json_summary.goal = goal
            output.json_summary.final_state = final_state
            output.json_summary.duration_ms = duration_ms

            logger.info("reporter.report_generated", incident_id=incident_id)
            return output
        except Exception as e:
            logger.error("reporter.report_failed", incident_id=incident_id, error=str(e))
            # Safe programmatic fallback report
            root_cause = hypotheses[-1].summary if hypotheses else "Failed to identify root cause"
            last_write = next(
                (tc.tool_name for tc in reversed(tool_calls) if tc.kind == "write"),
                "none",
            )

            citations = [tc.id for tc in tool_calls]
            summary = ReporterSummary(
                incident_id=incident_id,
                goal=goal,
                final_state=final_state,
                root_cause=root_cause,
                fix_applied=last_write,
                verification_passed=bool(verification_passed),
                evidence_citations=citations,
                duration_ms=duration_ms,
            )

            fallback_md = (
                f"# SRE Incident Postmortem — {incident_id}\n\n"
                f"**Goal**: {goal}\n"
                f"**Final State**: {final_state}\n"
                f"**Duration**: {duration_desc}\n\n"
                f"## Root Cause\n{root_cause}\n\n"
                f"## Summary of Steps\n"
                f"Executed write fix action: `{last_write}`. "
                f"Verification status: {verification_passed}.\n"
            )

            return ReporterResponse(markdown=fallback_md, json_summary=summary)
