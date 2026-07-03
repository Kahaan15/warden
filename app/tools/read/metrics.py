import typing

from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class GetContainerStatsInput(BaseModel):
    """Input parameters for get_container_stats tool."""

    container_name: str = Field(description="Name of the container to query stats for")


class GetContainerStatsTool(BaseTool):
    """Fetch CPU, memory, and network metrics for a managed container."""

    spec = ToolSpec(
        name="get_container_stats",
        kind=ToolKind.READ,
        description="Fetch CPU, memory, and network usage metrics for a managed container.",
        input_schema=GetContainerStatsInput,
        requires_approval=False,
    )

    def __init__(self, docker_client: DockerClientWrapper):
        self.docker_client = docker_client

    async def run_impl(self, params: GetContainerStatsInput) -> dict[str, typing.Any]:
        raw_stats = await self.docker_client.get_container_stats(params.container_name)

        # ── Calculate CPU % ──────────────────────────────────
        cpu_stats = raw_stats.get("cpu_stats", {})
        precpu_stats = raw_stats.get("precpu_stats", {})

        cpu_usage = cpu_stats.get("cpu_usage", {})
        precpu_usage = precpu_stats.get("cpu_usage", {})

        cpu_delta = cpu_usage.get("total_usage", 0) - precpu_usage.get("total_usage", 0)
        system_delta = cpu_stats.get("system_cpu_usage", 0) - precpu_stats.get(
            "system_cpu_usage", 0
        )

        # Default to 1 if percpu_usage is empty/missing
        online_cpus = cpu_stats.get(
            "online_cpus", len(cpu_usage.get("percpu_usage", [])) or 1
        )

        cpu_percent = 0.0
        if system_delta > 0 and cpu_delta > 0:
            cpu_percent = (cpu_delta / system_delta) * online_cpus * 100.0

        # ── Calculate Memory ─────────────────────────────────
        memory_stats = raw_stats.get("memory_stats", {})
        mem_usage = memory_stats.get("usage", 0)
        mem_limit = memory_stats.get("limit", 0)

        # If cache information is present, subtract it for active memory usage representation
        mem_stats = memory_stats.get("stats", {})
        cache = mem_stats.get("cache", 0) or mem_stats.get("inactive_file", 0)
        active_mem = max(0, mem_usage - cache)

        mem_percent = 0.0
        if mem_limit > 0:
            mem_percent = (active_mem / mem_limit) * 100.0

        # ── Calculate Network RX/TX ──────────────────────────
        networks = raw_stats.get("networks", {})
        rx_bytes = 0
        tx_bytes = 0
        for net_data in networks.values():
            rx_bytes += net_data.get("rx_bytes", 0)
            tx_bytes += net_data.get("tx_bytes", 0)

        return {
            "container_name": params.container_name,
            "cpu_percentage": round(cpu_percent, 2),
            "memory_usage_bytes": active_mem,
            "memory_limit_bytes": mem_limit,
            "memory_percentage": round(mem_percent, 2),
            "network_rx_bytes": rx_bytes,
            "network_tx_bytes": tx_bytes,
        }
