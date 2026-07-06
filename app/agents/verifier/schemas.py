"""Verifier agent structured output schemas (§8.3).

These models define the contract between the Verifier (LLM) and the
Orchestrator (deterministic Python).
"""

from pydantic import BaseModel, Field


class VerificationStep(BaseModel):
    """A single planned diagnostic read-tool invocation to run as part of verification."""

    tool_name: str = Field(
        description="Name of the read-only tool to call (must exist in the registry)"
    )
    params: dict[str, object] = Field(
        default_factory=dict,
        description="Parameters to pass to the tool"
    )
    rationale: str = Field(
        description="Why this diagnostic tool call helps verify service recovery"
    )


class VerificationOutcome(BaseModel):
    """The outcome evaluation of the verification phase."""

    passed: bool | None = Field(
        default=None,
        description=(
            "True if verification succeeded, False if it failed, "
            "None if still investigating"
        )
    )
    evidence: list[str] = Field(
        default_factory=list,
        description=(
            "Grounded facts and data points collected from tool outputs "
            "supporting the result"
        )
    )
    explanation: str = Field(
        description="Step-by-step SRE rationale explaining why the fix passed or failed validation"
    )


class VerifierResponse(BaseModel):
    """The structured response schema for the Verifier Agent."""

    action: str = Field(
        description=(
            "One of: 'investigate' (run diagnostic read-tools), "
            "'complete' (verification finished)"
        )
    )
    next_steps: list[VerificationStep] = Field(
        default_factory=list,
        description=(
            "Ordered list of read-only tool steps to run next "
            "(present when action='investigate', max 3 steps)"
        )
    )
    outcome: VerificationOutcome | None = Field(
        default=None,
        description="Present when action='complete'"
    )
