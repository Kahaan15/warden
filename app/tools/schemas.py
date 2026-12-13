"""Tool-name to input-schema mapping — the contract agents must satisfy.

Built from the tool classes themselves (``spec`` is a class attribute, so no
Docker client is needed), which keeps this in lockstep with the registry
without instantiating anything.

This exists so an agent's proposed tool call can be validated against the
tool's real input schema *at agent-output validation time*, before the step is
scheduled. A small local model that omits a required parameter then gets a
Pydantic validation error fed back and retries, instead of burning an
investigation step on a call the Executor is guaranteed to reject.
"""

from __future__ import annotations

import typing

if typing.TYPE_CHECKING:
    from pydantic import BaseModel


def _build_input_schemas() -> dict[str, type[BaseModel]]:
    """Collect ``{tool_name: input_schema}`` from every tool class."""
    from app.tools.read.containers import ListContainersTool
    from app.tools.read.deploys import GetRecentDeploysTool
    from app.tools.read.disk import GetDiskUsageTool
    from app.tools.read.health import CheckDependencyHealthTool
    from app.tools.read.logs import GetContainerLogsTool
    from app.tools.read.metrics import GetContainerStatsTool
    from app.tools.write.git_pull import GitPullTool
    from app.tools.write.prune import DockerPruneTool
    from app.tools.write.restart import RestartContainerTool
    from app.tools.write.restart_service import RestartServiceTool

    tool_classes = (
        ListContainersTool,
        GetContainerLogsTool,
        GetContainerStatsTool,
        CheckDependencyHealthTool,
        GetRecentDeploysTool,
        GetDiskUsageTool,
        RestartContainerTool,
        RestartServiceTool,
        DockerPruneTool,
        GitPullTool,
    )
    return {cls.spec.name: cls.spec.input_schema for cls in tool_classes}


TOOL_INPUT_SCHEMAS: dict[str, type[BaseModel]] = _build_input_schemas()


def validate_tool_params(tool_name: str, params: dict[str, typing.Any]) -> None:
    """Validate ``params`` against the named tool's input schema.

    Args:
        tool_name: Registry tool name.
        params: Candidate parameters emitted by an agent.

    Raises:
        ValueError: If the parameters do not satisfy the tool's input schema.
            The message names the offending fields so the model can correct it
            on retry.
    """
    schema = TOOL_INPUT_SCHEMAS.get(tool_name)
    if schema is None:
        # Unknown names are rejected by the Literal types in the agent schemas;
        # nothing further to check here.
        return
    try:
        schema(**params)
    except Exception as e:
        # The message is fed back to the model as a retry prompt, so it must say
        # exactly what to send. A bare Pydantic error left a 7B model unable to
        # self-correct across five attempts during a live run.
        json_schema = schema.model_json_schema()
        required = sorted(json_schema.get("required", []))
        properties = json_schema.get("properties", {})
        fields = ", ".join(
            f"{name} ({info.get('type', 'any')})" for name, info in properties.items()
        )
        raise ValueError(
            f"Invalid params for tool '{tool_name}': {e}. "
            f"Required fields: {required or 'none'}. "
            f"Accepted fields: {fields or 'none'}. "
            f"Send params as an object using exactly these field names, "
            f"for example: {{'{required[0]}': '...'}}"
            if required
            else (
                f"Invalid params for tool '{tool_name}': {e}. "
                f"This tool takes no required fields; send an empty object."
            )
        ) from e
