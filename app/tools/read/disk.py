import typing

from pydantic import BaseModel

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class GetDiskUsageInput(BaseModel):
    """Input parameters for get_disk_usage tool (none required)."""


class GetDiskUsageTool(BaseTool):
    """Retrieve disk space statistics for Docker containers, images, and volumes."""

    spec = ToolSpec(
        name="get_disk_usage",
        kind=ToolKind.READ,
        description=(
            "Retrieve the disk space used by Docker images, volumes, and each "
            "managed container's writable layer. Reports sizes only, not free "
            "space or limits."
        ),
        input_schema=GetDiskUsageInput,
        requires_approval=False,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: GetDiskUsageInput) -> dict[str, typing.Any]:
        df_data = await self.docker_client.system_df()

        # Parse summaries
        images_size = 0
        images_active = 0
        for img in df_data.get("Images", []) or []:
            images_size += img.get("Size", 0)
            if img.get("Containers", 0) > 0:
                images_active += 1

        containers_size = 0
        per_container = []
        for cnt in df_data.get("Containers", []) or []:
            size = cnt.get("SizeRw", 0)
            containers_size += size
            name = next(iter(cnt.get("Names") or []), "").lstrip("/")
            if name and name.startswith(self.docker_client.managed_prefix):
                per_container.append({"name": name, "writable_bytes": size})
        per_container.sort(key=lambda entry: entry["writable_bytes"], reverse=True)

        volumes_size = 0
        for vol in df_data.get("Volumes", []) or []:
            usage = vol.get("UsageData", {})
            if usage:
                volumes_size += usage.get("Size", 0)

        return {
            "images": {
                "count": len(df_data.get("Images", []) or []),
                "total_size_bytes": images_size,
                "active_count": images_active,
            },
            "containers": {
                "count": len(df_data.get("Containers", []) or []),
                "total_size_bytes": containers_size,
                "managed": per_container,
            },
            "volumes": {
                "count": len(df_data.get("Volumes", []) or []),
                "total_size_bytes": volumes_size,
            },
            "total_docker_bytes": images_size + containers_size + volumes_size,
        }
