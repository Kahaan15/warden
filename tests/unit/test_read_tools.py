import typing
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.tools.read.containers import ListContainersInput, ListContainersTool
from app.tools.read.deploys import GetRecentDeploysInput, GetRecentDeploysTool
from app.tools.read.disk import GetDiskUsageInput, GetDiskUsageTool
from app.tools.read.health import CheckDependencyHealthInput, CheckDependencyHealthTool
from app.tools.read.logs import GetContainerLogsInput, GetContainerLogsTool
from app.tools.read.metrics import GetContainerStatsInput, GetContainerStatsTool


async def test_list_containers_tool() -> None:
    mock_client = AsyncMock()
    mock_client.list_containers.return_value = [
        {
            "Name": "/target_backend",
            "State": {"Status": "running", "Health": {"Status": "healthy"}},
            "RestartCount": 2,
            "Config": {"Image": "target_backend_img"},
            "Created": "2026-07-03T12:00:00Z",
        },
        {
            "Name": "/target_worker",
            "State": {"Status": "exited"},
            "RestartCount": 5,
            "Config": {"Image": "target_worker_img"},
            "Created": "2026-07-03T12:10:00Z",
        },
    ]

    tool = ListContainersTool(mock_client)

    # Check listing all
    res = await tool.run(ListContainersInput())
    assert res.success is True
    containers = res.data["containers"]
    assert len(containers) == 2
    assert containers[0]["name"] == "target_backend"
    assert containers[0]["status"] == "running"
    assert containers[0]["health"] == "healthy"
    assert containers[0]["restart_count"] == 2
    assert containers[1]["name"] == "target_worker"
    assert containers[1]["status"] == "exited"
    assert containers[1]["health"] == "none"

    # Check filtering by status
    res_filtered = await tool.run(ListContainersInput(status_filter="running"))
    assert len(res_filtered.data["containers"]) == 1
    assert res_filtered.data["containers"][0]["name"] == "target_backend"


async def test_get_container_logs_tool() -> None:
    mock_client = AsyncMock()
    mock_client.get_container_logs.return_value = ["line1", "line2"]

    tool = GetContainerLogsTool(mock_client)
    res = await tool.run(GetContainerLogsInput(container_name="target_api", tail=2))
    assert res.success is True
    assert res.data["logs"] == ["line1", "line2"]
    mock_client.get_container_logs.assert_called_with(
        container_name="target_api", tail=2, since=None, grep=None
    )


async def test_get_container_stats_tool() -> None:
    mock_client = AsyncMock()
    # Mock CPU delta and system delta stats
    mock_client.get_container_stats.return_value = {
        "cpu_stats": {
            "cpu_usage": {"total_usage": 50000000, "percpu_usage": [0, 0]},
            "system_cpu_usage": 100000000,
            "online_cpus": 2,
        },
        "precpu_stats": {"cpu_usage": {"total_usage": 40000000}, "system_cpu_usage": 80000000},
        "memory_stats": {
            "usage": 200 * 1024 * 1024,
            "limit": 1024 * 1024 * 1024,
            "stats": {"cache": 50 * 1024 * 1024},
        },
        "networks": {"eth0": {"rx_bytes": 1234, "tx_bytes": 5678}},
    }

    tool = GetContainerStatsTool(mock_client)
    res = await tool.run(GetContainerStatsInput(container_name="target_api"))

    assert res.success is True
    stats = res.data
    # cpu: (10000000 / 20000000) * 2 * 100 = 100.0%
    assert stats["cpu_percentage"] == 100.0
    # mem usage minus cache: 200 - 50 = 150MB
    assert stats["memory_usage_bytes"] == 150 * 1024 * 1024
    # mem percent: 150MB / 1024MB = 14.65%
    assert stats["memory_percentage"] == 14.65
    assert stats["network_rx_bytes"] == 1234
    assert stats["network_tx_bytes"] == 5678


async def test_check_dependency_health_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    # We mock httpx.AsyncClient GET request
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.text = "OK payload"

    class MockAsyncClient:
        def __init__(self, *args: typing.Any, **kwargs: typing.Any) -> None:
            pass

        async def __aenter__(self) -> "MockAsyncClient":
            return self

        async def __aexit__(
            self,
            exc_type: typing.Any,
            exc_val: typing.Any,
            exc_tb: typing.Any,
        ) -> None:
            pass

        async def get(self, url: str) -> MagicMock:
            return mock_response

    monkeypatch.setattr("httpx.AsyncClient", MockAsyncClient)

    tool = CheckDependencyHealthTool()
    # Must target an allowlisted dependency: arbitrary hosts are refused (Â§17.2,
    # covered by tests/unit/test_health_tool_allowlist.py).
    res = await tool.run(CheckDependencyHealthInput(url="http://target_backend-api:8080/health"))

    assert res.success is True
    assert res.data["reachable"] is True
    assert res.data["status_code"] == 200
    assert res.data["body_snippet"] == "OK payload"


async def test_get_recent_deploys_tool() -> None:
    mock_client = AsyncMock()
    mock_client.inspect_container.return_value = {
        "Image": "sha256:digest123456",
        "Created": "2026-07-03T10:00:00Z",
        "Config": {"Image": "target_backend_api:latest"},
    }

    tool = GetRecentDeploysTool(mock_client)
    res = await tool.run(GetRecentDeploysInput(container_name="target_api"))

    assert res.success is True
    assert res.data["image_name"] == "target_backend_api:latest"
    assert res.data["image_digest"] == "sha256:digest123456"
    assert res.data["deployed_at"] == "2026-07-03T10:00:00Z"
    assert len(res.data["history"]) == 1


async def test_get_disk_usage_tool() -> None:
    mock_client = AsyncMock()
    mock_client.system_df.return_value = {
        "Images": [{"Size": 1000, "Containers": 1}, {"Size": 2000, "Containers": 0}],
        "Containers": [{"SizeRw": 50}],
        "Volumes": [{"UsageData": {"Size": 500}}],
    }

    tool = GetDiskUsageTool(mock_client)
    res = await tool.run(GetDiskUsageInput())

    assert res.success is True
    assert res.data["images"]["count"] == 2
    assert res.data["images"]["total_size_bytes"] == 3000
    assert res.data["images"]["active_count"] == 1
    assert res.data["containers"]["count"] == 1
    assert res.data["containers"]["total_size_bytes"] == 50
    assert res.data["volumes"]["count"] == 1
    assert res.data["volumes"]["total_size_bytes"] == 500
    assert res.data["total_docker_bytes"] == 3550


async def test_list_containers_shows_why_a_container_is_not_well() -> None:
    """Exit details and the failed probe's last line reach the Planner; healthy ones stay short."""
    client = AsyncMock()
    probe = {"ExitCode": 1, "Output": "Traceback\n  File x\nHTTP Error 503: Service Unavailable\n"}
    client.list_containers.return_value = [
        {
            "Name": "/target_a",
            "State": {
                "Status": "exited",
                "ExitCode": 137,
                "OOMKilled": True,
                "FinishedAt": "2026-12-26T08:00:00Z",
            },
        },
        {
            "Name": "/target_b",
            "State": {"Status": "running", "Health": {"Status": "unhealthy", "Log": [probe]}},
        },
        {
            "Name": "/target_c",
            "State": {
                "Status": "running",
                "ExitCode": 0,
                "Health": {"Status": "healthy", "Log": [{"ExitCode": 0, "Output": "ok"}]},
            },
        },
    ]

    a, b, c = (await ListContainersTool(client).run(ListContainersInput())).data["containers"]

    assert (a["exit_code"], a["oom_killed"], a["finished_at"]) == (
        137,
        True,
        "2026-12-26T08:00:00Z",
    )
    assert b["last_health_failure"] == "HTTP Error 503: Service Unavailable"
    assert not {"exit_code", "last_health_failure"} & c.keys()


async def test_slow_health_check_says_it_timed_out() -> None:
    """httpx gives timeouts an empty message, which told the Planner nothing."""
    with patch("httpx.AsyncClient.get", side_effect=httpx.ReadTimeout("")):
        result = await CheckDependencyHealthTool().run(
            CheckDependencyHealthInput(url="http://localhost:8080/health", timeout_seconds=5)
        )

    assert result.data["reachable"] is False
    assert result.data["error"] == "timed out: connected, but no response within 5s"
