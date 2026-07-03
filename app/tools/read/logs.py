import typing

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class GetContainerLogsInput(BaseModel):
    """Input parameters for get_container_logs tool."""

    container_name: str = Field(description="Name of the container to retrieve logs from")
    tail: int = Field(default=100, description="Number of recent log lines to retrieve")
    since: str | None = Field(default=None, description="Only logs created since this timestamp")
    grep: str | None = Field(default=None, description="Optional text filter pattern to search for")


class GetContainerLogsTool(BaseTool):
    """Fetch logs for a managed container, optionally filtered by grep."""

    spec = ToolSpec(
        name="get_container_logs",
        kind=ToolKind.READ,
        description=(
            "Fetch logs for a managed container, optionally filtered by a "
            "grep search string pattern."
        ),
        input_schema=GetContainerLogsInput,
        requires_approval=False,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: GetContainerLogsInput) -> dict[str, typing.Any]:
        logs = await self.docker_client.get_container_logs(
            container_name=params.container_name,
            tail=params.tail,
            since=params.since,
            grep=params.grep,
        )
        return {"logs": logs}
