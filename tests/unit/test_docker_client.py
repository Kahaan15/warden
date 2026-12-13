from unittest.mock import AsyncMock, MagicMock

import pytest

from app.tools.docker_client import ContainerNotManagedError, DockerClientWrapper


def test_prefix_validator_accepts_target() -> None:
    wrapper = DockerClientWrapper(base_url="unix:///var/run/docker.sock", managed_prefix="target_")
    # Should not raise exception
    wrapper._validate_container_name("target_api")
    wrapper._validate_container_name("/target_worker")


def test_prefix_validator_rejects_non_target() -> None:
    wrapper = DockerClientWrapper(base_url="unix:///var/run/docker.sock", managed_prefix="target_")
    with pytest.raises(ContainerNotManagedError):
        wrapper._validate_container_name("api_target")

    with pytest.raises(ContainerNotManagedError):
        wrapper._validate_container_name("postgres")

    with pytest.raises(ContainerNotManagedError):
        wrapper._validate_container_name("/warden")


async def test_list_containers_filters_non_target() -> None:
    wrapper = DockerClientWrapper(base_url="unix:///var/run/docker.sock", managed_prefix="target_")

    # Mock aiodocker client
    mock_docker = MagicMock()
    mock_container_target = AsyncMock()
    mock_container_target.show.return_value = {
        "Name": "/target_backend-api",
        "State": {"Status": "running"},
    }

    mock_container_other = AsyncMock()
    mock_container_other.show.return_value = {
        "Name": "/warden",
        "State": {"Status": "running"},
    }

    mock_docker.containers.list = AsyncMock(
        return_value=[mock_container_target, mock_container_other]
    )
    wrapper.client = mock_docker

    containers = await wrapper.list_containers()
    assert len(containers) == 1
    assert containers[0]["Name"] == "/target_backend-api"


async def test_get_container_logs_with_grep() -> None:
    wrapper = DockerClientWrapper(base_url="unix:///var/run/docker.sock", managed_prefix="target_")

    mock_docker = MagicMock()
    mock_container = AsyncMock()
    mock_container.log = AsyncMock(
        return_value=[
            "2026-07-03 INFO connection accepted\n",
            "2026-07-03 ERROR database timeout occurred\n",
            "2026-07-03 INFO connection closed\n",
        ]
    )
    mock_docker.containers.get = AsyncMock(return_value=mock_container)
    wrapper.client = mock_docker

    # Test logs with no grep
    all_logs = await wrapper.get_container_logs("target_api", tail=10)
    assert len(all_logs) == 3

    # Test logs with grep
    filtered_logs = await wrapper.get_container_logs("target_api", grep="ERROR")
    assert len(filtered_logs) == 1
    assert "database timeout occurred" in filtered_logs[0]
