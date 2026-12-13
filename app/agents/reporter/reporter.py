"""Reporter agent wrapper (§8.4, Week 7 deliverable).

LLM-powered agent that takes the complete incident trace and generates
a structured postmortem report.
"""

from __future__ import annotations

import json
import re
import typing

from pydantic_ai import Agent
from pydantic_ai.settings import ModelSettings

from app.agents.planner.planner import create_model, structured_output
from app.agents.planner.prompts import neutralize_boundary
from app.agents.reporter.prompts import REPORTER_SYSTEM_PROMPT, REPORTER_TRACE_TEMPLATE
from app.agents.reporter.schemas import ReporterResponse, ReporterSummary
from app.observability.logging import get_logger
from app.observability.metrics import WARDEN_UNGROUNDED_CITATIONS_TOTAL

if typing.TYPE_CHECKING:
    from pydantic_ai.models import Model

    from app.db.models import Hypothesis, StateTransition, ToolCall

logger = get_logger(__name__)


CITATION_RE = re.compile(r"\btc_[0-9a-f]{6}\b")


def ground_citations(
    output: ReporterResponse,
    valid_ids: set[str],
    incident_id: str,
) -> ReporterResponse:
    """Strip evidence citations that reference no stored tool call (§1.3.4, §8.4).

    The Reporter's system prompt forbids citing an ID that is not in the trace,
    but a prompt is not an enforcement mechanism — small models invent
    plausible-looking IDs. Design Principle #4 requires every claim to be
    traceable to a real tool call, so invented IDs are removed from the
    structured summary and counted, rather than silently trusted.

    The Markdown body is left intact but any ungrounded inline citation is
    logged, so the discrepancy is visible in the audit trail instead of
    disappearing.

    Args:
        output: The Reporter's structured response.
        valid_ids: Tool-call IDs that actually exist for this incident.
        incident_id: Incident under report, for log correlation.

    Returns:
        The same response with ``evidence_citations`` reduced to real IDs.
    """
    cited = list(output.json_summary.evidence_citations)
    grounded = [c for c in cited if c in valid_ids]
    invented = [c for c in cited if c not in valid_ids]

    inline = set(CITATION_RE.findall(output.markdown or ""))
    inline_invented = sorted(inline - valid_ids)

    if invented or inline_invented:
        WARDEN_UNGROUNDED_CITATIONS_TOTAL.inc(len(invented) + len(inline_invented))
        logger.warning(
            "reporter.ungrounded_citations",
            incident_id=incident_id,
            invented_summary_citations=invented,
            invented_inline_citations=inline_invented,
            valid_tool_call_ids=sorted(valid_ids),
        )

    output.json_summary.evidence_citations = grounded
    return output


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
            output_type=structured_output(ReporterResponse, model),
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

        prompt = REPORTER_TRACE_TEMPLATE.format(
            goal=neutralize_boundary(goal, "incident_trace"),
            incident_id=incident_id,
            final_state=final_state,
            duration=duration_desc,
            trace_logs=neutralize_boundary(trace_logs, "incident_trace"),
        )

        try:
            result = await self.agent.run(prompt)

            # Record token usage in Prometheus
            if hasattr(result, "usage") and result.usage:
                input_tokens = getattr(result.usage, "input_tokens", 0)
                output_tokens = getattr(result.usage, "output_tokens", 0)
                if isinstance(input_tokens, (int, float)) and isinstance(
                    output_tokens, (int, float)
                ):
                    from app.observability.metrics import WARDEN_LLM_TOKENS_TOTAL

                    WARDEN_LLM_TOKENS_TOTAL.labels(agent="reporter", direction="in").inc(
                        input_tokens
                    )
                    WARDEN_LLM_TOKENS_TOTAL.labels(agent="reporter", direction="out").inc(
                        output_tokens
                    )

            output = result.output

            # Add fallback overrides if LLM misses incident_id/goal
            output.json_summary.incident_id = incident_id
            output.json_summary.goal = goal
            output.json_summary.final_state = final_state
            output.json_summary.duration_ms = duration_ms

            # Enforce Design Principle #4: no claim without a real tool call
            output = ground_citations(
                output,
                valid_ids={tc.id for tc in tool_calls},
                incident_id=incident_id,
            )

            logger.info(
                "reporter.report_generated",
                incident_id=incident_id,
                citations=len(output.json_summary.evidence_citations),
            )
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
