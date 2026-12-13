"""Planner agent structured output schemas (§8.1).

These models define the contract between the Planner (LLM) and the
Orchestrator (deterministic Python). Every LLM response is validated
against these schemas — if the LLM produces invalid output, PydanticAI
will retry with the validation error fed back into the prompt.
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.tools.names import ReadToolName, WriteToolName
from app.tools.schemas import validate_tool_params


class ToolStep(BaseModel):
    """A single planned read-tool invocation with its rationale."""

    tool_name: ReadToolName = Field(
        description="Name of the read tool to call (must be one of the registry read tools)"
    )
    params: dict[str, object] = Field(
        default_factory=dict, description="Parameters to pass to the tool"
    )
    rationale: str = Field(description="Why this tool call advances the investigation")

    @model_validator(mode="after")
    def _check_params(self) -> "ToolStep":
        """Reject a step whose params do not satisfy the tool's input schema.

        Raising here means PydanticAI feeds the error back to the model and
        retries, rather than the Executor rejecting the call after the step has
        already been spent (§10.1).
        """
        validate_tool_params(self.tool_name, self.params)
        return self


class Hypothesis(BaseModel):
    """The Planner's current root-cause hypothesis (§8.1).

    This object is updated after every observation — the confidence
    should increase as supporting evidence accumulates and decrease
    when contradicting evidence appears. The Orchestrator uses
    `confidence` to decide when to transition states.
    """

    summary: str = Field(description="One-sentence root-cause hypothesis")
    confidence: float = Field(
        ge=0.0, le=1.0, description="Confidence in this hypothesis (0.0 = no idea, 1.0 = certain)"
    )
    supporting_evidence: list[str] = Field(
        default_factory=list,
        description="List of tool_call_ids or observations that support this hypothesis",
    )
    contradicting_evidence: list[str] = Field(
        default_factory=list,
        description="List of tool_call_ids or observations that contradict this hypothesis",
    )


class InvestigationPlan(BaseModel):
    """Structured output from the Planner agent (§8.1).

    Emitted at the start and after every observation. Contains the
    next steps to take and the running hypothesis.
    """

    next_steps: list[ToolStep] = Field(
        description="Ordered list of read-tool calls to execute next (1-3 steps)"
    )
    hypothesis: Hypothesis = Field(
        description="Current root-cause hypothesis based on all evidence so far"
    )
    reasoning: str = Field(
        description=(
            "Step-by-step reasoning explaining how the observations "
            "led to this hypothesis and these next steps"
        )
    )


class ProposedFix(BaseModel):
    """Emitted when confidence is high enough to propose a write action.

    The Orchestrator uses this to transition to AWAITING_APPROVAL.
    """

    tool_name: WriteToolName = Field(description="Name of the WRITE tool to execute as the fix")
    params: dict[str, object] = Field(description="Parameters for the write tool")
    blast_radius: str = Field(description="Human-readable description of what this fix affects")
    rationale: str = Field(description="Why this specific fix addresses the root cause")
    expected_outcome: str = Field(
        description=(
            "What should be true after this fix is applied — "
            "the Verifier will check this claim (§8.3)"
        )
    )
    hypothesis: Hypothesis = Field(description="The final hypothesis backing this proposed fix")

    @model_validator(mode="after")
    def _check_params(self) -> "ProposedFix":
        """Reject a proposed fix whose params do not satisfy the write tool's schema."""
        validate_tool_params(self.tool_name, self.params)
        return self


class PlannerResponse(BaseModel):
    """Union-like response: the Planner either continues investigating or proposes a fix."""

    action: Literal["investigate", "propose_fix", "escalate"] = Field(
        description=(
            "One of: 'investigate' (continue gathering evidence), "
            "'propose_fix' (confident enough to suggest a write action), "
            "'escalate' (not confident, plan exhausted)"
        )
    )
    investigation_plan: InvestigationPlan | None = Field(
        default=None, description="Present when action='investigate'"
    )
    proposed_fix: ProposedFix | None = Field(
        default=None, description="Present when action='propose_fix'"
    )
    escalation_reason: str | None = Field(
        default=None, description="Present when action='escalate'"
    )
