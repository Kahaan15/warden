import typing

from pydantic import BaseModel

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class DockerPruneInput(BaseModel):
    """Input parameters for docker_prune tool (none required)."""


class DockerPruneTool(BaseTool):
    """Reclaim disk space from stopped managed containers and dangling images."""

    spec = ToolSpec(
        name="docker_prune",
        kind=ToolKind.WRITE,
        description=(
            "Reclaim disk space by removing stopped containers in the managed namespace "
            "and dangling (untagged, unused) images. Never touches volumes, running "
            "containers, or containers outside the managed prefix."
        ),
        input_schema=DockerPruneInput,
        requires_approval=True,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: DockerPruneInput) -> dict[str, typing.Any]:
        return await self.docker_client.prune()
