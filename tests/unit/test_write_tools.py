from unittest.mock import AsyncMock

import pytest

from app.tools.docker_client import ContainerNotManagedError, DockerClientWrapper
from app.tools.write.git_pull import GitPullInput, GitPullTool
from app.tools.write.prune import DockerPruneInput, DockerPruneTool
from app.tools.write.restart import RestartContainerInput, RestartContainerTool
from app.tools.write.restart_service import RestartServiceInput, RestartServiceTool


@pytest.fixture
def mock_docker_client() -> AsyncMock:
    """Mock DockerClientWrapper with async method stubs."""
    mock = AsyncMock(spec=DockerClientWrapper)
    mock.managed_prefix = "target_"
    return mock


async def test_restart_container_tool_success(mock_docker_client: AsyncMock) -> None:
    """restart_container tool calls container restart method."""
    mock_docker_client.restart_container.return_value = {
        "status": "restarted",
        "container_name": "target_backend",
    }
    tool = RestartContainerTool(docker_client=mock_docker_client)
    params = RestartContainerInput(container_name="target_backend")

    result = await tool.run(params)
    assert result.success is True
    assert result.data["status"] == "restarted"
    assert result.data["container_name"] == "target_backend"
    mock_docker_client.restart_container.assert_awaited_once_with("target_backend")


async def test_restart_container_tool_prefix_failure(mock_docker_client: AsyncMock) -> None:
    """restart_container tool validates container prefix."""
    # Simulate validation exception
    mock_docker_client.restart_container.side_effect = ContainerNotManagedError(
        "postgres", "target_"
    )
    tool = RestartContainerTool(docker_client=mock_docker_client)
    params = RestartContainerInput(container_name="postgres")

    result = await tool.run(params)
    assert result.success is False
    error = result.error
    assert error is not None
    assert "not managed" in error.lower() or "target_" in error


async def test_restart_service_tool_success(mock_docker_client: AsyncMock) -> None:
    """restart_service tool calls service restart method."""
    mock_docker_client.restart_service.return_value = {
        "status": "restarted",
        "service_name": "backend",
        "containers": ["target_backend_1", "target_backend_2"],
    }
    tool = RestartServiceTool(docker_client=mock_docker_client)
    params = RestartServiceInput(service_name="backend")

    result = await tool.run(params)
    assert result.success is True
    assert result.data["service_name"] == "backend"
    assert len(result.data["containers"]) == 2
    mock_docker_client.restart_service.assert_awaited_once_with("backend")


async def test_docker_prune_tool_success(mock_docker_client: AsyncMock) -> None:
    """docker_prune tool calls prune method."""
    mock_docker_client.prune.return_value = {
        "containers": {"ContainersDeleted": ["c1"], "SpaceReclaimed": 100},
        "images": {"ImagesDeleted": [{"Deleted": "img1"}], "SpaceReclaimed": 500},
    }
    tool = DockerPruneTool(docker_client=mock_docker_client)
    params = DockerPruneInput()

    result = await tool.run(params)
    assert result.success is True
    assert "containers" in result.data
    assert "images" in result.data
    mock_docker_client.prune.assert_awaited_once()


async def test_git_pull_tool_stub_raises() -> None:
    """git_pull tool raises NotImplementedError since it is a stub."""
    tool = GitPullTool()
    params = GitPullInput()

    result = await tool.run(params)
    assert result.success is False
    error = result.error
    assert error is not None
    assert "not implemented" in error.lower()
