"""Tool registry introspection endpoint (§7.1).

``GET /tools`` exposes the allowlist itself: every tool Warden can run, its
kind, whether it requires approval, and its input schema. The registry is a
static allowlist rather than a plugin system (§10.2), so this endpoint is a
complete and honest description of the system's entire capability surface —
"the attack surface is the union of hand-written tool functions, full stop".
"""

from __future__ import annotations

import typing

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

router = APIRouter()


class ToolDescription(BaseModel):
    """Public description of one registered tool."""

    name: str = Field(description="Registry name used to invoke the tool")
    kind: str = Field(description="'read' (autonomous) or 'write' (approval-gated)")
    description: str = Field(description="What the tool does")
    requires_approval: bool = Field(
        description="Whether a parameter-scoped approval token is required to execute"
    )
    timeout_seconds: int = Field(description="Per-call timeout enforced by the tool layer")
    max_calls_per_incident: int = Field(
        description="Per-incident call budget enforced by the Executor"
    )
    input_schema: dict[str, typing.Any] = Field(
        description="JSON Schema for the tool's validated input model"
    )


class ToolListResponse(BaseModel):
    """The full tool allowlist, split by kind."""

    read_tools: list[ToolDescription]
    write_tools: list[ToolDescription]
    total: int


def _describe(spec: typing.Any) -> ToolDescription:
    """Convert a ToolSpec into its public description."""
    return ToolDescription(
        name=spec.name,
        kind=spec.kind.value,
        description=spec.description,
        requires_approval=spec.requires_approval,
        timeout_seconds=spec.timeout_seconds,
        max_calls_per_incident=spec.max_calls_per_incident,
        input_schema=spec.input_schema.model_json_schema(),
    )


@router.get(
    "/tools",
    response_model=ToolListResponse,
    tags=["tools"],
    summary="Introspect the tool allowlist",
)
async def list_tools(request: Request) -> ToolListResponse:
    """Return every registered tool, its schema, and its safety classification."""
    registry = request.app.state.registry

    read_tools = [_describe(spec) for spec in registry.list_read_tools()]
    write_tools = [_describe(spec) for spec in registry.list_write_tools()]

    return ToolListResponse(
        read_tools=read_tools,
        write_tools=write_tools,
        total=len(read_tools) + len(write_tools),
    )
