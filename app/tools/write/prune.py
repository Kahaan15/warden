import typing

from pydantic import BaseModel

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class DockerPruneInput(BaseModel):
    """Input parameters for docker_prune tool (none required)."""


class DockerPruneTool(BaseTool):
    """Reclaims disk space by pruning Docker resources (stub for Week 2)."""

    spec = ToolSpec(
        name="docker_prune",
        kind=ToolKind.WRITE,
        description="Reclaim unused disk space by pruning containers and volumes.",
        input_schema=DockerPruneInput,
        requires_approval=True,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: DockerPruneInput) -> dict[str, typing.Any]:
        return {
            "status": "skipped",
            "message": "Write tools require approval and are stubbed out for Week 2.",
        }
