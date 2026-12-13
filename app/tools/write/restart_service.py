import typing

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class RestartServiceInput(BaseModel):
    """Input parameters for restart_service tool."""

    service_name: str = Field(description="Name of Compose service to restart")


class RestartServiceTool(BaseTool):
    """Restart a Compose-level service (stub for Week 2/3)."""

    spec = ToolSpec(
        name="restart_service",
        kind=ToolKind.WRITE,
        description="Restart a Compose-level service (may restart multiple containers).",
        input_schema=RestartServiceInput,
        requires_approval=True,
        # several containers, restarted one after another. The default 10s
        # equalled Docker's own stop grace period, so slow shutdowns timed out.
        timeout_seconds=120,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: RestartServiceInput) -> dict[str, typing.Any]:
        return await self.docker_client.restart_service(params.service_name)
