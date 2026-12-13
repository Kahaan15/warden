"""Verifier agent structured output schemas (§8.3).

These models define the contract between the Verifier (LLM) and the
Orchestrator (deterministic Python).
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.tools.names import ReadToolName
from app.tools.schemas import validate_tool_params


class VerificationStep(BaseModel):
    """A single planned diagnostic read-tool invocation to run as part of verification."""

    tool_name: ReadToolName = Field(
        description="Name of the read-only tool to call (must be a registry read tool)"
    )
    params: dict[str, object] = Field(
        default_factory=dict, description="Parameters to pass to the tool"
    )
    rationale: str = Field(
        description="Why this diagnostic tool call helps verify service recovery"
    )

    @model_validator(mode="after")
    def _check_params(self) -> "VerificationStep":
        """Reject a diagnostic step whose params do not satisfy the tool's schema."""
        validate_tool_params(self.tool_name, self.params)
        return self


class VerificationOutcome(BaseModel):
    """The outcome evaluation of the verification phase."""

    passed: bool | None = Field(
        default=None,
        description=(
            "True if verification succeeded, False if it failed, None if still investigating"
        ),
    )
    evidence: list[str] = Field(
        default_factory=list,
        description=(
            "Grounded facts and data points collected from tool outputs supporting the result"
        ),
    )
    explanation: str = Field(
        description="Step-by-step SRE rationale explaining why the fix passed or failed validation"
    )


class VerifierResponse(BaseModel):
    """The structured response schema for the Verifier Agent."""

    action: Literal["investigate", "complete"] = Field(
        description=(
            "One of: 'investigate' (run diagnostic read-tools), 'complete' (verification finished)"
        )
    )
    next_steps: list[VerificationStep] = Field(
        default_factory=list,
        description=(
            "Ordered list of read-only tool steps to run next "
            "(present when action='investigate', max 3 steps)"
        ),
    )
    outcome: VerificationOutcome | None = Field(
        default=None, description="Present when action='complete'"
    )
