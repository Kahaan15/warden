"""PydanticAI planner agent (§8.1, Week 4 deliverable).

Input: user's goal, memory context, current observations.
Output: PlannerResponse (InvestigationPlan | ProposedFix | escalation).
Boundary: the Planner NEVER calls a tool itself — it only emits plans.

The agent is stateless between calls — all context (observations, prior
hypotheses) is passed via the message history. The Orchestrator manages
the conversation state and feeds observations back as user messages.
"""

from __future__ import annotations

import os
import typing

from pydantic_ai import Agent
from pydantic_ai.settings import ModelSettings

from app.agents.planner.prompts import (
    PLANNER_SYSTEM_PROMPT,
    build_initial_message,
    build_observation_message,
    build_tool_descriptions,
)
from app.agents.planner.schemas import PlannerResponse
from app.observability.logging import get_logger

if typing.TYPE_CHECKING:
    from pydantic_ai.models import Model

    from app.tools.registry import ToolRegistry

logger = get_logger(__name__)


def create_model(
    model_str: str,
    base_url: str | None = None,
    api_key: str | None = None,
) -> typing.Any:
    """Create a PydanticAI model instance from string name and parameters."""
    if model_str.startswith("ollama:"):
        model_name = model_str.split("ollama:", 1)[1]
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider
        actual_base_url = base_url or "http://localhost:11434/v1"
        actual_api_key = api_key or "ollama"
        provider = OpenAIProvider(base_url=actual_base_url, api_key=actual_api_key)
        return OpenAIChatModel(model_name, provider=provider)
    else:
        from pydantic_ai.models import infer_model
        if base_url:
            os.environ["OPENAI_BASE_URL"] = base_url
        if api_key:
            os.environ["OPENAI_API_KEY"] = api_key
        return infer_model(model_str)


class PlannerAgent:
    """LLM-powered investigation planner.

    Wraps a PydanticAI Agent configured for structured output.
    Each investigation maintains a message_history that accumulates
    observations across the Orchestrator's investigation loop.
    """

    def __init__(
        self,
        model: str,
        registry: ToolRegistry,
        base_url: str | None = None,
        timeout: int = 120,
    ) -> None:
        """Initialize the PlannerAgent.

        Args:
            model: PydanticAI model identifier
                   (e.g. 'ollama:qwen2.5:7b' or 'openai:gpt-4o').
            registry: Tool registry to introspect available tools.
            base_url: Optional base URL override for the LLM provider.
            timeout: Request timeout in seconds.
        """
        self.registry = registry

        # Build the tool descriptions for the system prompt
        tool_descriptions = self._build_tool_descriptions()

        # Format the system prompt with tool info
        # Memory context is left as a placeholder — populated per-call
        system_prompt = PLANNER_SYSTEM_PROMPT.format(
            available_tools=tool_descriptions,
            memory_context="No past incidents available yet.",
        )

        # Configure the PydanticAI agent with structured output
        model_settings = ModelSettings(timeout=timeout)

        # Create model instance
        model_instance: Model | str = create_model(model, base_url)

        self.agent = Agent(
            model=model_instance,
            output_type=PlannerResponse,
            system_prompt=system_prompt,
            retries=2,
            model_settings=model_settings,
        )

        logger.info(
            "planner.initialized",
            model=model,
            num_read_tools=len(self.registry.list_read_tools()),
        )

    def _build_tool_descriptions(self) -> str:
        """Introspect the registry and format read tool descriptions."""
        read_specs = self.registry.list_read_tools()
        tool_info = []
        for spec in read_specs:
            # Get the JSON schema from the input model
            schema = spec.input_schema.model_json_schema()
            properties = schema.get("properties", {})
            param_desc = ", ".join(
                f"{name}: {info.get('type', 'any')}"
                f" ({info.get('description', 'no description')})"
                for name, info in properties.items()
            ) or "none"

            tool_info.append({
                "name": spec.name,
                "description": spec.description,
                "parameters": param_desc,
            })
        return build_tool_descriptions(tool_info)

    async def create_initial_plan(
        self,
        goal: str,
        context: dict[str, typing.Any] | None = None,
        memory_context: str | None = None,
    ) -> tuple[PlannerResponse, list[typing.Any]]:
        """Generate the first investigation plan from a goal.

        Args:
            goal: The user's stated problem.
            context: Optional caller-supplied context dict.
            memory_context: Optional formatted memory from past incidents.

        Returns:
            A tuple of (PlannerResponse, message_history) where
            message_history should be passed to subsequent refine calls.
        """
        # If memory context is provided, rebuild the system prompt
        if memory_context:
            tool_descriptions = self._build_tool_descriptions()
            system_prompt = PLANNER_SYSTEM_PROMPT.format(
                available_tools=tool_descriptions,
                memory_context=memory_context,
            )
            # Update the agent's system prompt for this run
            self.agent = Agent(
                model=self.agent.model,
                output_type=PlannerResponse,
                system_prompt=system_prompt,
                retries=2,
                model_settings=self.agent.model_settings,
            )

        initial_message = build_initial_message(goal, context)

        result = await self.agent.run(initial_message)

        logger.info(
            "planner.initial_plan_generated",
            action=result.output.action,
            num_steps=(
                len(result.output.investigation_plan.next_steps)
                if result.output.investigation_plan
                else 0
            ),
            confidence=(
                result.output.investigation_plan.hypothesis.confidence
                if result.output.investigation_plan
                else None
            ),
        )

        return result.output, result.all_messages()

    async def refine(
        self,
        tool_name: str,
        tool_call_id: str,
        params: dict[str, typing.Any],
        result_data: dict[str, typing.Any],
        success: bool,
        message_history: list[typing.Any],
    ) -> tuple[PlannerResponse, list[typing.Any]]:
        """Refine the hypothesis after a tool observation.

        Args:
            tool_name: Name of the tool that was executed.
            tool_call_id: Unique tool call ID for citation.
            params: Parameters the tool was called with.
            result_data: The tool's data dictionary.
            success: Whether the tool call succeeded.
            message_history: The accumulated conversation history.

        Returns:
            A tuple of (PlannerResponse, updated_message_history).
        """
        observation = build_observation_message(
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

        logger.info(
            "planner.hypothesis_refined",
            action=result.output.action,
            confidence=(
                result.output.investigation_plan.hypothesis.confidence
                if result.output.investigation_plan
                else (
                    result.output.proposed_fix.hypothesis.confidence
                    if result.output.proposed_fix
                    else None
                )
            ),
        )

        return result.output, result.all_messages()
