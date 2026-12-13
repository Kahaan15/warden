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
        # one container: up to RESTART_GRACE_SECONDS to stop, then start-up. The default 10s
        # equalled Docker's own stop grace period, so slow shutdowns timed out.
        timeout_seconds=60,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: RestartContainerInput) -> dict[str, typing.Any]:
        return await self.docker_client.restart_container(params.container_name)
