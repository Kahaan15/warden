import asyncio
import typing

import pytest

from app.config import get_settings
from app.tools.docker_client import DockerClientWrapper
from app.tools.read.containers import ListContainersInput, ListContainersTool
from app.tools.read.health import CheckDependencyHealthInput, CheckDependencyHealthTool
from app.tools.read.logs import GetContainerLogsInput, GetContainerLogsTool
from app.tools.read.metrics import GetContainerStatsInput, GetContainerStatsTool


# Check if Docker is available at module import time
def check_docker() -> bool:
    loop = asyncio.new_event_loop()
    try:
        settings = get_settings()
        client = DockerClientWrapper(
            base_url=settings.docker_base_url, managed_prefix=settings.managed_container_prefix
        )
        loop.run_until_complete(client.connect())
        loop.run_until_complete(client.close())
        return True
    except Exception:
        return False
    finally:
        loop.close()


has_docker = check_docker()

if not has_docker:
    pytestmark = pytest.mark.skip(reason="Docker daemon is not running or socket is not accessible")
else:
    pytestmark = pytest.mark.asyncio


# Function-scoped deliberately: aiodocker binds its aiohttp connector to the
# event loop that ran connect(), and each test gets its own loop. A
# module-scoped async fixture therefore fails with "Future attached to a
# different loop" on every test after the first.
@pytest.fixture
async def integration_client() -> typing.AsyncGenerator[DockerClientWrapper, None]:
    settings = get_settings()
    client = DockerClientWrapper(
        base_url=settings.docker_base_url, managed_prefix=settings.managed_container_prefix
    )
    await client.connect()
    yield client
    await client.close()


async def test_docker_list_containers_integration(
    integration_client: DockerClientWrapper,
) -> None:
    """List containers integration test."""
    tool = ListContainersTool(integration_client)
    res = await tool.run(ListContainersInput())
    assert res.success is True
    containers = res.data.get("containers", [])

    names = {c["name"] for c in containers}
    if "target_backend-api" not in names:
        pytest.skip(
            "Target stack is not running. Run 'docker compose -f "
            "infra/docker-compose.target.yml up -d' first."
        )

    assert "target_backend-api" in names
    assert "target_worker" in names
    assert "target_redis" in names
    assert "target_postgres" in names


async def test_docker_get_logs_integration(integration_client: DockerClientWrapper) -> None:
    """Fetch logs integration test."""
    tool = ListContainersTool(integration_client)
    res = await tool.run(ListContainersInput())
    names = {c["name"] for c in res.data.get("containers", [])}
    if "target_backend-api" not in names:
        pytest.skip("Target stack not running")

    logs_tool = GetContainerLogsTool(integration_client)
    res_logs = await logs_tool.run(
        GetContainerLogsInput(container_name="target_backend-api", tail=5)
    )
    assert res_logs.success is True
    assert "logs" in res_logs.data


async def test_docker_get_stats_integration(integration_client: DockerClientWrapper) -> None:
    """Fetch stats integration test."""
    tool = ListContainersTool(integration_client)
    res = await tool.run(ListContainersInput())
    names = {c["name"] for c in res.data.get("containers", [])}
    if "target_backend-api" not in names:
        pytest.skip("Target stack not running")

    stats_tool = GetContainerStatsTool(integration_client)
    res_stats = await stats_tool.run(GetContainerStatsInput(container_name="target_backend-api"))
    assert res_stats.success is True
    assert res_stats.data["container_name"] == "target_backend-api"
    assert "memory_usage_bytes" in res_stats.data
    assert "cpu_percentage" in res_stats.data


async def test_http_dependency_health_integration() -> None:
    """HTTP dependency health integration test."""
    tool = CheckDependencyHealthTool()
    res = await tool.run(
        CheckDependencyHealthInput(url="http://localhost:8080/health", timeout_seconds=2)
    )
    if not res.data.get("reachable"):
        pytest.skip("Target backend-api is not listening on http://localhost:8080")

    assert res.success is True
    assert res.data["reachable"] is True
    assert res.data["status_code"] == 200
