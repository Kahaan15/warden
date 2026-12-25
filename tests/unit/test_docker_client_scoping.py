"""Docker client behaviour that mocks of the wrapper itself could never catch.

Every other tool test mocks ``DockerClientWrapper`` wholesale, which is how two
real defects survived: the wrapper called ``client.get(...)`` and
``client.post(...)``, which do not exist on ``aiodocker.Docker``. Disk usage was
therefore always reported as zero, and prune never pruned. These tests mock one
level lower — the aiodocker client — so the wrapper's own calls are exercised.
"""

from __future__ import annotations

import struct
import typing
from unittest.mock import AsyncMock, MagicMock

import aiodocker
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.config import get_settings
from app.db import crud
from app.db.models import Incident
from app.memory import retrieval
from app.tools.docker_client import DockerClientWrapper
from app.tools.read.disk import GetDiskUsageInput, GetDiskUsageTool


def _container(name: str, status: str) -> MagicMock:
    """An aiodocker container stand-in with the given name and state."""
    container = MagicMock()
    container.show = AsyncMock(return_value={"Name": f"/{name}", "State": {"Status": status}})
    container.delete = AsyncMock()
    return container


def _wrapper_with(client: MagicMock) -> DockerClientWrapper:
    wrapper = DockerClientWrapper(base_url="mock://", managed_prefix="target_")
    wrapper.client = client
    return wrapper


def test_wrapper_only_uses_methods_aiodocker_actually_has() -> None:
    """Pin the API surface the wrapper relies on to the real library."""
    assert hasattr(aiodocker.Docker, "_query_json")
    assert not hasattr(aiodocker.Docker, "get")
    assert not hasattr(aiodocker.Docker, "post")


async def test_prune_removes_only_stopped_managed_containers() -> None:
    """§14.1: Warden must never delete a container outside its namespace.

    Docker's ``containers/prune`` removes every stopped container on the host,
    so prune selects containers itself.
    """
    stopped_target = _container("target_old-job", "exited")
    dead_target = _container("target_crashed", "dead")
    created_target = _container("target_never_started", "created")
    running_target = _container("target_backend-api", "running")
    stopped_foreign = _container("someone_elses_db", "exited")
    stopped_warden = _container("warden", "exited")

    client = MagicMock()
    client.containers.list = AsyncMock(
        return_value=[
            stopped_target,
            dead_target,
            created_target,
            running_target,
            stopped_foreign,
            stopped_warden,
        ]
    )
    client._query_json = AsyncMock(return_value={"ImagesDeleted": None, "SpaceReclaimed": 0})

    result = await _wrapper_with(client).prune()

    assert sorted(result["containers"]["removed"]) == [
        "target_crashed",
        "target_never_started",
        "target_old-job",
    ]
    stopped_target.delete.assert_awaited_once()
    dead_target.delete.assert_awaited_once()
    created_target.delete.assert_awaited_once()
    running_target.delete.assert_not_awaited()
    stopped_foreign.delete.assert_not_awaited()
    stopped_warden.delete.assert_not_awaited()

    # Images: dangling only, via the request helper that actually exists.
    client._query_json.assert_awaited_once_with(
        "images/prune", "POST", params={"filters": '{"dangling": ["true"]}'}
    )


async def test_disk_usage_reads_system_df() -> None:
    """get_disk_usage reports real numbers from /system/df."""
    client = MagicMock()
    client._query_json = AsyncMock(
        return_value={
            "Images": [{"Size": 100, "Containers": 1}, {"Size": 50, "Containers": 0}],
            "Containers": [{"SizeRw": 300}],
            "Volumes": [{"UsageData": {"Size": 7}}],
        }
    )
    tool = GetDiskUsageTool(_wrapper_with(client))

    result = await tool.run(GetDiskUsageInput())

    assert result.success is True
    assert result.data["total_docker_bytes"] == 457
    client._query_json.assert_awaited_once_with("system/df")


async def test_disk_usage_names_the_managed_container_that_grew() -> None:
    """Managed containers are listed largest first; others count only in the total."""
    client = MagicMock()
    client._query_json = AsyncMock(
        return_value={
            "Containers": [
                {"Names": ["/target_worker"], "SizeRw": 5},
                {"Names": ["/target_backend-api"], "SizeRw": 300},
                {"Names": ["/someone_elses"], "SizeRw": 1000},
                {"Names": ["/target_redis"]},
            ],
        }
    )

    result = await GetDiskUsageTool(_wrapper_with(client)).run(GetDiskUsageInput())

    assert result.success is True
    assert result.data["containers"]["total_size_bytes"] == 1305
    assert result.data["containers"]["managed"] == [
        {"name": "target_backend-api", "writable_bytes": 300},
        {"name": "target_worker", "writable_bytes": 5},
        {"name": "target_redis", "writable_bytes": 0},
    ]


async def test_disk_usage_failure_is_reported_not_zeroed() -> None:
    """A failed disk check must not masquerade as an empty, healthy disk."""
    client = MagicMock()
    client._query_json = AsyncMock(side_effect=aiodocker.DockerError(403, "denied"))
    tool = GetDiskUsageTool(_wrapper_with(client))

    result = await tool.run(GetDiskUsageInput())

    assert result.success is False
    assert "denied" in (result.error or "")


@pytest.mark.parametrize("stored_dims", [768, 64])
async def test_memory_skips_embeddings_from_a_different_space(
    test_engine: AsyncEngine, stored_dims: int
) -> None:
    """Vectors of different sizes are not compared.

    Truncating one to fit the other produced a number that looked like a
    similarity score but measured nothing.
    """
    settings = get_settings()
    async with AsyncSession(test_engine) as session:
        session.add(
            Incident(
                id="inc_dims",
                goal="database connection issue",
                state="RESOLVED",
                created_at="2026-07-06T10:00:00Z",
                updated_at="2026-07-06T10:15:00Z",
            )
        )
        await session.flush()
        vector: list[float] = [1.0] * stored_dims
        await crud.create_memory(
            session,
            "inc_dims",
            struct.pack(f"{stored_dims}f", *vector),
            "other-model",
            "summary",
        )
        await session.commit()

        # The offline stub embeds the query with the 128-dim fallback.
        results = await retrieval.retrieve_similar_incidents(
            session, "database connection issue", settings, similarity_threshold=0.0
        )

    assert results == []


async def test_memory_records_the_embedding_model_not_the_chat_model(
    test_engine: AsyncEngine,
) -> None:
    """The stored model name must be the one that produced the vector."""
    settings = get_settings()
    async with AsyncSession(test_engine) as session:
        session.add(
            Incident(
                id="inc_model_name",
                goal="g",
                state="RESOLVED",
                created_at="2026-07-06T10:00:00Z",
                updated_at="2026-07-06T10:15:00Z",
            )
        )
        await session.flush()
        await retrieval.store_incident_memory(session, "inc_model_name", "s", "g", settings)
        await session.commit()
        memories: typing.Sequence[typing.Any] = await crud.get_all_memories(session)

    assert memories[0].embedding_model == settings.embedding_model
    assert memories[0].embedding_model != settings.llm_model


def test_restart_tools_outlast_dockers_stop_grace_period() -> None:
    """A restart must not time out while Docker is still stopping the container.

    With a 10s tool timeout and Docker's 10s stop grace period, a container slow
    to shut down timed out in CI: the tool reported failure while Docker went on
    to complete the restart, so the audit trail contradicted what happened.
    """
    from app.tools.docker_client import RESTART_GRACE_SECONDS
    from app.tools.write.restart import RestartContainerTool
    from app.tools.write.restart_service import RestartServiceTool

    for tool in (RestartContainerTool, RestartServiceTool):
        assert tool.spec.timeout_seconds >= RESTART_GRACE_SECONDS * 3, tool.spec.name


async def test_restart_passes_an_explicit_grace_period() -> None:
    """The stop grace period is set by Warden, not left to each container's config."""
    from app.tools.docker_client import RESTART_GRACE_SECONDS

    container = MagicMock()
    container.restart = AsyncMock()
    client = MagicMock()
    client.containers.get = AsyncMock(return_value=container)

    await _wrapper_with(client).restart_container("target_backend-api")

    container.restart.assert_awaited_once_with(t=RESTART_GRACE_SECONDS)
