"""Verifier agent wrapper (§8.3, Week 6 deliverable).

Input: goal, executed fix details, and the expected outcome.
Output: VerifierResponse (VerificationStep list | VerificationOutcome).
Boundary: Only allowed to read tool definitions. Writes are filtered out.
"""

from __future__ import annotations

import typing

from pydantic_ai import Agent
from pydantic_ai.settings import ModelSettings

from app.agents.planner.planner import create_model, structured_output
from app.agents.planner.prompts import build_tool_descriptions_from_specs
from app.agents.verifier.prompts import (
    VERIFIER_SYSTEM_PROMPT,
    build_verdict_message,
    build_verification_initial_message,
    build_verification_observation_message,
)
from app.agents.verifier.schemas import VerifierResponse
from app.observability.logging import get_logger

if typing.TYPE_CHECKING:
    from pydantic_ai.models import Model

    from app.tools.registry import ToolRegistry

logger = get_logger(__name__)


class VerifierAgent:
    """LLM-powered verifier agent.

    Introspects only read-only tools and validates service recovery.
    """

    def __init__(
        self,
        model: str,
        registry: ToolRegistry,
        base_url: str | None = None,
        timeout: int = 120,
    ) -> None:
        """Initialize the VerifierAgent.

        Filters registry to restrict access to read-only tools.
        """
        self.registry = registry

        # Build descriptions only for READ tools
        tool_descriptions = self._build_tool_descriptions()

        # Format system prompt
        system_prompt = VERIFIER_SYSTEM_PROMPT.format(available_tools=tool_descriptions)

        model_settings = ModelSettings(timeout=timeout)
        model_instance: Model | str = create_model(model, base_url)

        self.agent = Agent(
            model=model_instance,
            output_type=structured_output(VerifierResponse, model),
            system_prompt=system_prompt,
            retries=2,
            model_settings=model_settings,
        )

        logger.info(
            "verifier.initialized",
            model=model,
            num_read_tools=len(self.registry.list_read_tools()),
        )

    def _build_tool_descriptions(self) -> str:
        """Format parameters and descriptions for READ tools only."""
        return build_tool_descriptions_from_specs(self.registry.list_read_tools())

    async def start_verification(
        self,
        goal: str,
        tool_name: str,
        params: dict[str, typing.Any],
        expected_outcome: str,
    ) -> tuple[VerifierResponse, list[typing.Any]]:
        """Start the automated verification loop.

        Args:
            goal: The original user symptom goal.
            tool_name: The name of the executed fix write tool.
            params: Parameters used during fix execution.
            expected_outcome: Expectation criteria.

        Returns:
            A tuple of (VerifierResponse, message_history).
        """
        initial_message = build_verification_initial_message(
            goal=goal,
            tool_name=tool_name,
            params=params,
            expected_outcome=expected_outcome,
        )

        result = await self.agent.run(initial_message)

        # Record token usage in Prometheus
        if hasattr(result, "usage") and result.usage:
            input_tokens = getattr(result.usage, "input_tokens", 0)
            output_tokens = getattr(result.usage, "output_tokens", 0)
            if isinstance(input_tokens, (int, float)) and isinstance(output_tokens, (int, float)):
                from app.observability.metrics import WARDEN_LLM_TOKENS_TOTAL

                WARDEN_LLM_TOKENS_TOTAL.labels(agent="verifier", direction="in").inc(input_tokens)
                WARDEN_LLM_TOKENS_TOTAL.labels(agent="verifier", direction="out").inc(output_tokens)

        logger.info(
            "verifier.started",
            action=result.output.action,
            num_steps=(len(result.output.next_steps) if result.output.next_steps else 0),
        )

        return result.output, result.all_messages()

    async def force_verdict(
        self,
        steps_used: int,
        message_history: list[typing.Any],
    ) -> tuple[VerifierResponse, list[typing.Any]]:
        """Require a verdict once the diagnostic step budget is spent.

        Without this, a Verifier that kept investigating until the budget ran out
        produced no outcome at all, and "no verdict" was recorded as a failed
        verification with no evidence — discarding a fix that, in a live run, had
        actually worked. Whether the fix worked is the Verifier's call to make on
        the evidence it gathered; running out of steps is not a verdict.

        Args:
            steps_used: Diagnostic steps already spent.
            message_history: Accumulated conversation history.

        Returns:
            A tuple of (VerifierResponse, updated_message_history).
        """
        result = await self.agent.run(
            build_verdict_message(steps_used), message_history=message_history
        )
        logger.info(
            "verifier.verdict_forced",
            steps_used=steps_used,
            action=result.output.action,
            passed=(result.output.outcome.passed if result.output.outcome else None),
        )
        return result.output, result.all_messages()

    async def refine_verification(
        self,
        tool_name: str,
        tool_call_id: str,
        params: dict[str, typing.Any],
        result_data: dict[str, typing.Any],
        success: bool,
        message_history: list[typing.Any],
    ) -> tuple[VerifierResponse, list[typing.Any]]:
        """Refine the verification decision based on fresh tool observations.

        Args:
            tool_name: Executed read tool name.
            tool_call_id: Tool call ID.
            params: Read tool parameters.
            result_data: Returned observation dictionary.
            success: Whether the tool invocation was successful.
            message_history: Conversation logs.

        Returns:
            A tuple of (VerifierResponse, updated_message_history).
        """
        observation = build_verification_observation_message(
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            params=params,
            result=result_data,
            success=success,
        )

        result = await self.agent.run(
            observation,
            message_history=message_history,
        )

        # Record token usage in Prometheus
        if hasattr(result, "usage") and result.usage:
            input_tokens = getattr(result.usage, "input_tokens", 0)
            output_tokens = getattr(result.usage, "output_tokens", 0)
            if isinstance(input_tokens, (int, float)) and isinstance(output_tokens, (int, float)):
                from app.observability.metrics import WARDEN_LLM_TOKENS_TOTAL

                WARDEN_LLM_TOKENS_TOTAL.labels(agent="verifier", direction="in").inc(input_tokens)
                WARDEN_LLM_TOKENS_TOTAL.labels(agent="verifier", direction="out").inc(output_tokens)

        logger.info(
            "verifier.refined",
            action=result.output.action,
            passed=(result.output.outcome.passed if result.output.outcome else None),
        )

        return result.output, result.all_messages()
