import typing

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class GetRecentDeploysInput(BaseModel):
    """Input parameters for get_recent_deploys tool."""

    container_name: str = Field(description="Name of the container to fetch deployment info for")


class GetRecentDeploysTool(BaseTool):
    """Retrieves deployment metadata like image digest and creation time."""

    spec = ToolSpec(
        name="get_recent_deploys",
        kind=ToolKind.READ,
        description=(
            "Retrieve deployment metadata (image name, digest, and creation time) "
            "for a container."
        ),
        input_schema=GetRecentDeploysInput,
        requires_approval=False,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: GetRecentDeploysInput) -> dict[str, typing.Any]:
        inspect_data = await self.docker_client.inspect_container(params.container_name)

        image_id = inspect_data.get("Image", "unknown")
        created_at = inspect_data.get("Created", "unknown")

        config = inspect_data.get("Config", {})
        image_name = config.get("Image", "unknown")

        return {
            "container_name": params.container_name,
            "image_name": image_name,
            "image_digest": image_id,
            "deployed_at": created_at,
            "history": [
                {
                    "event": "deployed",
                    "image_name": image_name,
                    "image_digest": image_id,
                    "timestamp": created_at,
                }
            ],
        }
