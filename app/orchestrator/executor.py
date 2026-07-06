"""Executor — calls tools, records audit trail (Week 3, §8.2).

Deliberately deterministic, NOT an LLM agent. Takes a single step from
the Planner's plan, validates against Tool Registry schema, executes,
records the raw result + structured audit-log row. Boring on purpose.
"""

import json
import secrets
import typing
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ToolCall
from app.observability.logging import get_logger
from app.tools.base import ToolResult
from app.tools.registry import ToolRegistry

logger = get_logger(__name__)


def generate_tool_call_id() -> str:
    """Generate a unique tool call ID (e.g. tc_7f3a2c) (§13.2)."""
    return f"tc_{secrets.token_hex(3)}"


class Executor:
    """Deterministic tool execution and audit logger layer."""

    def __init__(self, registry: ToolRegistry, session: AsyncSession) -> None:
        """Initialize the Executor.

        Args:
            registry: The tool registry to look up tools.
            session: Async database session.
        """
        self.registry = registry
        self.session = session

    async def execute_step(
        self,
        incident_id: str,
        tool_name: str,
        params_dict: dict[str, typing.Any],
        approval_token: str | None = None,
    ) -> ToolResult:
        """Validate parameters, execute a tool, and write an audit log entry.

        Args:
            incident_id: The ID of the incident running this step.
            tool_name: The name of the tool to invoke.
            params_dict: Key-value dictionary of arguments for the tool.
            approval_token: Optional approval token if it's a write tool.

        Returns:
            The standard ToolResult.

        Raises:
            ToolNotFoundError: If the tool is not in the registry.
            ValidationError: If Pydantic fails validation of params_dict.
        """
        tool = self.registry.get(tool_name)
        started_at_str = datetime.now(UTC).isoformat()

        # Pydantic validation constructs the model instance from raw dictionary
        validated_params = tool.spec.input_schema(**params_dict)

        # Run the tool (timing is internally wrapped by BaseTool.run)
        result = await tool.run(validated_params)

        # Persist the tool call details in the database audit log (§13.2)
        tool_call_id = generate_tool_call_id()
        tool_call = ToolCall(
            id=tool_call_id,
            incident_id=incident_id,
            tool_name=tool_name,
            kind=tool.spec.kind.value,
            params_json=json.dumps(params_dict),
            result_json=json.dumps(result.data) if result.success else None,
            success=1 if result.success else 0,
            approval_token=approval_token,
            started_at=started_at_str,
            duration_ms=result.duration_ms,
        )
        self.session.add(tool_call)
        result.data["tool_call_id"] = tool_call_id

        logger.info(
            "executor.step_executed",
            incident_id=incident_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            success=result.success,
            duration_ms=result.duration_ms,
        )

        return result
