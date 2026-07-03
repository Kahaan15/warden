import typing

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class RestartContainerInput(BaseModel):
    """Input parameters for restart_container tool."""

    container_name: str = Field(description="Name of container to restart")


class RestartContainerTool(BaseTool):
    """Restart a target managed container (stub for Week 2)."""

    spec = ToolSpec(
        name="restart_container",
        kind=ToolKind.WRITE,
        description="Restart a target managed container.",
        input_schema=RestartContainerInput,
        requires_approval=True,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: RestartContainerInput) -> dict[str, typing.Any]:
        # Enforce validation in stub as well
        self.docker_client._validate_container_name(params.container_name)
        return {
            "status": "skipped",
            "message": "Write tools require approval and are stubbed out for Week 2.",
        }
