import typing

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper

# Enough for an error line; a health probe can print a whole traceback.
_MAX_HEALTH_OUTPUT = 200


def _last_health_output(state: dict[str, typing.Any]) -> str | None:
    """Return the last line the most recent failed health probe printed, if any."""
    probes = (state.get("Health") or {}).get("Log") or []
    if not probes or probes[-1].get("ExitCode") == 0:
        return None
    lines = str(probes[-1].get("Output") or "").strip().splitlines()
    return lines[-1].strip()[:_MAX_HEALTH_OUTPUT] if lines else None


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
            "status, health, and restart count. Stopped containers also show their "
            "exit code, when they stopped, and whether the kernel killed them for "
            "memory (oom_killed); unhealthy ones show why the last health probe failed."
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

            health = (state.get("Health") or {}).get("Status", "none")
            restart_count = inspect_data.get("RestartCount", 0)  # top level, not in State
            image = inspect_data.get("Config", {}).get("Image", "unknown")
            created_at = inspect_data.get("Created", "unknown")

            entry = {
                "name": name,
                "status": status,
                "health": health,
                "restart_count": restart_count,
                "image": image,
                "created_at": created_at,
            }
            if status in ("exited", "dead", "restarting"):
                entry["exit_code"] = state.get("ExitCode")
                entry["oom_killed"] = state.get("OOMKilled", False)
                entry["finished_at"] = state.get("FinishedAt")
                if state.get("Error"):
                    entry["error"] = state["Error"]
            elif probe := _last_health_output(state):
                entry["last_health_failure"] = probe
            result.append(entry)

        return {"containers": result}
