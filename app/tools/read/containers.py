import typing

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class ListContainersInput(BaseModel):
    """Input parameters for list_containers tool."""

    status_filter: str | None = Field(
        default=None, description="Optional status filter (e.g., 'running', 'exited')"
    )


class ListContainersTool(BaseTool):
    """List containers starting with the managed prefix with status and health."""

    spec = ToolSpec(
        name="list_containers",
        kind=ToolKind.READ,
        description=(
            "List all containers starting with the managed prefix with their "
            "status, health, and restart count."
        ),
        input_schema=ListContainersInput,
        requires_approval=False,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: ListContainersInput) -> dict[str, typing.Any]:
        containers_data = await self.docker_client.list_containers()

        result = []
        for inspect_data in containers_data:
            name = inspect_data.get("Name", "").lstrip("/")
            state = inspect_data.get("State", {})
            status = state.get("Status", "unknown")

            # Apply status filter if provided
            if params.status_filter and status != params.status_filter:
                continue

            health = state.get("Health", {}).get("Status", "none")
            restart_count = state.get("RestartCount", 0)
            image = inspect_data.get("Config", {}).get("Image", "unknown")
            created_at = inspect_data.get("Created", "unknown")

            result.append(
                {
                    "name": name,
                    "status": status,
                    "health": health,
                    "restart_count": restart_count,
                    "image": image,
                    "created_at": created_at,
                }
            )

        return {"containers": result}
