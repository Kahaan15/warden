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

from app.db import crud
from app.db.models import ToolCall
from app.observability.logging import get_logger
from app.observability.metrics import WARDEN_TOOL_CALL_DURATION_SECONDS, WARDEN_TOOL_CALLS_TOTAL
from app.security.approval import authorize_execution
from app.tools.base import ToolKind, ToolResult, authorized_write
from app.tools.registry import ToolRegistry

logger = get_logger(__name__)


def generate_tool_call_id() -> str:
    """Generate a unique tool call ID (e.g. tc_7f3a2c) (§13.2)."""
    return f"tc_{secrets.token_hex(3)}"


class ToolCallLimitExceededError(RuntimeError):
    """Raised when a tool exceeds its per-incident call budget (§10.1)."""

    def __init__(self, tool_name: str, incident_id: str, limit: int) -> None:
        super().__init__(
            f"Tool '{tool_name}' has already been called {limit} times for incident "
            f"'{incident_id}', which is its max_calls_per_incident limit."
        )
        self.tool_name = tool_name
        self.incident_id = incident_id
        self.limit = limit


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

        # §10.1 runaway-loop bound: a tool may only be called so many times
        # within one incident, regardless of what drove the loop.
        calls_so_far = await crud.count_tool_calls(self.session, incident_id, tool_name)
        if calls_so_far >= tool.spec.max_calls_per_incident:
            raise ToolCallLimitExceededError(
                tool_name, incident_id, tool.spec.max_calls_per_incident
            )

        # Pydantic validation constructs the model instance from raw dictionary
        validated_params = tool.spec.input_schema(**params_dict)

        # The approval gate (§10.4). A WRITE tool runs only with a token that was
        # approved for this exact tool and these exact parameters, has not
        # expired, and has not already been used to execute. READ tools are
        # autonomous and never reach this branch (§1.3.2).
        if tool.spec.kind == ToolKind.WRITE:
            await authorize_execution(self.session, approval_token, tool_name, params_dict)
            with authorized_write(tool_name):
                result = await tool.run(validated_params)
        else:
            result = await tool.run(validated_params)

        # Persist the tool call details in the database audit log (§13.2)
        tool_call_id = generate_tool_call_id()
        tool_call = ToolCall(
            id=tool_call_id,
            incident_id=incident_id,
            tool_name=tool_name,
            kind=tool.spec.kind.value,
            params_json=json.dumps(params_dict),
            # Persist the error too: discarding it on failure loses exactly the
            # detail the Reporter needs to cite when explaining what went wrong.
            result_json=json.dumps(result.data if result.success else {"error": result.error}),
            success=1 if result.success else 0,
            approval_token=approval_token,
            started_at=started_at_str,
            duration_ms=result.duration_ms,
        )
        self.session.add(tool_call)
        result.data["tool_call_id"] = tool_call_id

        # Observe Prometheus metrics
        kind_str = tool.spec.kind.value
        success_str = str(result.success).lower()
        WARDEN_TOOL_CALLS_TOTAL.labels(tool=tool_name, kind=kind_str, success=success_str).inc()
        WARDEN_TOOL_CALL_DURATION_SECONDS.labels(tool=tool_name, kind=kind_str).observe(
            result.duration_ms / 1000.0
        )

        logger.info(
            "executor.step_executed",
            incident_id=incident_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            success=result.success,
            duration_ms=result.duration_ms,
        )

        return result
