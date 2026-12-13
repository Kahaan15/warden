import json
import subprocess
import typing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.tools.base import BaseTool, ToolResult, authorized_write
from app.tools.docker_client import ContainerNotManagedError, DockerClientWrapper
from app.tools.write.git_pull import GitPullInput, GitPullTool
from app.tools.write.prune import DockerPruneInput, DockerPruneTool
from app.tools.write.restart import RestartContainerInput, RestartContainerTool
from app.tools.write.restart_service import RestartServiceInput, RestartServiceTool


async def run_authorized(tool: BaseTool, params: BaseModel) -> ToolResult:
    """Run a write tool inside an authorized context.

    Write tools refuse to execute outside the approval gate (§10.4). These
    tests exercise each tool's own behaviour, so they authorize explicitly;
    tests/unit/test_approval_gate.py covers what happens without it.
    """
    with authorized_write(tool.spec.name):
        return await tool.run(params)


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

    result = await run_authorized(tool, params)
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

    result = await run_authorized(tool, params)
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

    result = await run_authorized(tool, params)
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

    result = await run_authorized(tool, params)
    assert result.success is True
    assert "containers" in result.data
    assert "images" in result.data
    mock_docker_client.prune.assert_awaited_once()


@pytest.fixture
def allow_git_repos(
    monkeypatch: pytest.MonkeyPatch,
) -> typing.Iterator[typing.Callable[..., None]]:
    """Return a helper that sets WARDEN_ALLOWED_GIT_REPOS for this test."""

    def _allow(*paths: Path) -> None:
        monkeypatch.setenv("WARDEN_ALLOWED_GIT_REPOS", json.dumps([str(p) for p in paths]))
        get_settings.cache_clear()

    yield _allow
    get_settings.cache_clear()


def _git(repo: Path, *args: str) -> None:
    """Run a git command for test setup, with a fixed identity."""
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=T", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


async def test_git_pull_refuses_repository_outside_allowlist(tmp_path: Path) -> None:
    """An approved token alone cannot aim a pull at an arbitrary directory."""
    tool = GitPullTool()

    result = await run_authorized(tool, GitPullInput(repo_path=str(tmp_path)))

    assert result.success is False
    assert "WARDEN_ALLOWED_GIT_REPOS" in (result.error or "")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("remote", "--upload-pack=touch /tmp/pwned; git-upload-pack"),
        ("remote", "-oProxyCommand=evil"),
        ("remote", "https://attacker.example/repo.git"),
        ("remote", "../../elsewhere"),
        ("branch", "--exec=evil"),
        ("branch", "main..other"),
    ],
)
def test_git_pull_rejects_option_and_url_injection(field: str, value: str) -> None:
    """remote and branch must be plain names: git parses a leading '-' as an option.

    "--upload-pack=<cmd>" in the remote position is arbitrary command execution,
    which a live probe confirmed before this validation existed (§1.3.1).
    """
    with pytest.raises(ValidationError):
        GitPullInput(repo_path="/repo", **{field: value})


async def test_git_pull_injection_payload_never_executes(
    tmp_path: Path, allow_git_repos: typing.Callable[..., None]
) -> None:
    """End to end: the original exploit payload cannot run a command."""
    marker = tmp_path / "PWNED"
    params = {
        "repo_path": str(tmp_path),
        "remote": f"--upload-pack=touch {marker.as_posix()}; git-upload-pack",
    }

    with pytest.raises(ValidationError):
        GitPullInput(**params)
    assert not marker.exists()


async def test_git_pull_fast_forwards_an_allowlisted_repository(
    tmp_path: Path, allow_git_repos: typing.Callable[..., None]
) -> None:
    """The hardened tool still does its job on a legitimate repository."""
    upstream, work = tmp_path / "upstream", tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(upstream)], check=True, capture_output=True)
    _git(upstream, "commit", "-q", "--allow-empty", "-m", "one")
    subprocess.run(
        ["git", "clone", "-q", str(upstream), str(work)], check=True, capture_output=True
    )
    _git(upstream, "commit", "-q", "--allow-empty", "-m", "two")
    allow_git_repos(work)

    result = await run_authorized(GitPullTool(), GitPullInput(repo_path=str(work)))

    assert result.success is True, result.error
    assert result.data["changed"] is True
    assert result.data["commit_before"] != result.data["commit_after"]


async def test_git_pull_rejects_missing_path(
    tmp_path: Path, allow_git_repos: typing.Callable[..., None]
) -> None:
    """A path that does not exist is refused before any git command runs."""
    allow_git_repos(tmp_path / "nope")
    tool = GitPullTool()

    result = await run_authorized(tool, GitPullInput(repo_path=str(tmp_path / "nope")))

    assert result.success is False
    assert "does not exist" in (result.error or "")


async def test_git_pull_rejects_non_repository(
    tmp_path: Path, allow_git_repos: typing.Callable[..., None]
) -> None:
    """A directory that is not a git repository is refused."""
    allow_git_repos(tmp_path)
    tool = GitPullTool()

    result = await run_authorized(tool, GitPullInput(repo_path=str(tmp_path)))

    assert result.success is False
    assert "not a git repository" in (result.error or "")


async def test_git_pull_refuses_dirty_working_tree(
    tmp_path: Path, allow_git_repos: typing.Callable[..., None]
) -> None:
    """§10.3: refuse to pull over uncommitted changes.

    Pulling across local modifications on a machine the agent is trying to
    repair turns one incident into two.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init"],
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "Test"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    (repo / "file.txt").write_text("committed", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True
    )

    # Dirty the tree.
    (repo / "file.txt").write_text("uncommitted change", encoding="utf-8")
    allow_git_repos(repo)

    tool = GitPullTool()
    result = await run_authorized(tool, GitPullInput(repo_path=str(repo)))

    assert result.success is False
    assert "not clean" in (result.error or "").lower()


async def test_git_pull_requires_approval() -> None:
    """git_pull is a write tool and is gated like every other write tool."""
    tool = GitPullTool()

    result = await tool.run(GitPullInput(repo_path="/tmp/whatever"))

    assert result.success is False
    assert "without an approval gate" in (result.error or "")
