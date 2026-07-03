from __future__ import annotations

import time
import typing
from abc import ABC, abstractmethod
from enum import StrEnum

from pydantic import BaseModel, Field

from app.observability.logging import get_logger

logger = get_logger(__name__)


class ToolKind(StrEnum):
    """The operational safety category of a tool."""

    READ = "read"
    WRITE = "write"


class ToolResult(BaseModel):
    """Standardized response from any tool invocation."""

    success: bool
    data: dict[str, typing.Any]
    error: str | None = None
    duration_ms: int


class ToolSpec(BaseModel):
    """Metadata detailing a tool's capabilities and constraints."""

    name: str
    kind: ToolKind
    description: str
    input_schema: type[BaseModel] = Field(exclude=True)
    requires_approval: bool
    timeout_seconds: int = 10
    max_calls_per_incident: int = 20


class BaseTool(ABC):
    """Abstract base class that all Warden tools must inherit from.

    Provides built-in timing measurements, schema validation hooks,
    and structured logging.
    """

    spec: ToolSpec

    def __init_subclass__(cls, **kwargs: typing.Any) -> None:
        super().__init_subclass__(**kwargs)
        # Ensure that requires_approval matches ToolKind automatically (§10.1)
        if hasattr(cls, "spec"):
            kind = cls.spec.kind
            expected_approval = kind == ToolKind.WRITE
            # Enforce that requires_approval is locked to ToolKind and not misconfigured
            if cls.spec.requires_approval != expected_approval:
                cls.spec.requires_approval = expected_approval

    @abstractmethod
    async def run_impl(self, params: typing.Any) -> dict[str, typing.Any]:
        """Core tool execution logic to be implemented by subclasses.

        Args:
            params: Parsed and validated input model matching self.spec.input_schema.

        Returns:
            A dict containing the execution results.
        """

    async def run(self, params: BaseModel) -> ToolResult:
        """Warden execution wrapper.

        Validates input parameters, measures latency, captures exceptions,
        and logs execution structure.
        """
        tool_name = self.spec.name
        logger.info("tool_call.started", tool=tool_name, params=params.model_dump())
        start_time = time.perf_counter()

        try:
            # Perform schema validation validation against input_schema
            if not isinstance(params, self.spec.input_schema):
                raise TypeError(
                    f"Invalid parameter type {type(params).__name__}, "
                    f"expected {self.spec.input_schema.__name__}"
                )

            data = await self.run_impl(params)
            duration_ms = int((time.perf_counter() - start_time) * 1000)

            logger.info(
                "tool_call.completed",
                tool=tool_name,
                success=True,
                duration_ms=duration_ms,
            )
            return ToolResult(
                success=True,
                data=data,
                duration_ms=duration_ms,
            )

        except Exception as e:
            duration_ms = int((time.perf_counter() - start_time) * 1000)
            error_msg = str(e)
            logger.error(
                "tool_call.failed",
                tool=tool_name,
                success=False,
                error=error_msg,
                duration_ms=duration_ms,
            )
            return ToolResult(
                success=False,
                data={},
                error=error_msg,
                duration_ms=duration_ms,
            )
