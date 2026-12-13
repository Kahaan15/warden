import asyncio
import re
import typing
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from app.config import get_settings
from app.tools.base import BaseTool, ToolKind, ToolSpec

# A configured remote's *name*, never a URL or a path: those would let a pull
# fetch from anywhere, and a value starting with "-" would be parsed by git as
# an option. "--upload-pack=<cmd>" in that position is arbitrary command
# execution, which is exactly what §1.3.1 forbids.
_REMOTE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

# A branch name in the conservative subset git-check-ref-format accepts.
_BRANCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")


class RepositoryNotAllowedError(ValueError):
    """Raised when git_pull targets a path outside the configured allowlist."""


class GitPullInput(BaseModel):
    """Input parameters for the git_pull tool."""

    repo_path: str = Field(description="Absolute path of the target repository to update")
    remote: str = Field(default="origin", description="Name of a configured git remote")
    branch: str | None = Field(
        default=None, description="Branch to pull; defaults to the checked-out branch"
    )

    @field_validator("remote")
    @classmethod
    def _check_remote(cls, value: str) -> str:
        """Accept only a plain remote name."""
        if not _REMOTE_NAME.fullmatch(value):
            raise ValueError(
                "remote must be the name of a configured git remote (letters, digits, "
                "'.', '_' or '-', not starting with '-'), not a URL, path or option"
            )
        return value

    @field_validator("branch")
    @classmethod
    def _check_branch(cls, value: str | None) -> str | None:
        """Accept only a plain branch name."""
        if value is None:
            return value
        if not _BRANCH_NAME.fullmatch(value) or ".." in value or value.endswith((".lock", "/")):
            raise ValueError(
                "branch must be a plain branch name (letters, digits, '.', '_', '/' or '-', "
                "not starting with '-')"
            )
        return value


def _check_repo_allowed(repo: Path, allowed: tuple[str, ...]) -> Path:
    """Resolve ``repo`` and require it to be one of the allowlisted repositories.

    Args:
        repo: The requested repository path.
        allowed: Repository paths the operator permits.

    Returns:
        The resolved path.

    Raises:
        RepositoryNotAllowedError: If the path is not allowlisted.
    """
    resolved = repo.resolve()
    permitted = {Path(p).resolve() for p in allowed}
    if resolved not in permitted:
        raise RepositoryNotAllowedError(
            f"Repository '{repo}' is not in WARDEN_ALLOWED_GIT_REPOS "
            f"({', '.join(sorted(str(p) for p in permitted)) or 'empty'})"
        )
    return resolved


class GitPullTool(BaseTool):
    """Pull the latest commits for a target repository.

    §10.3 requires this to run "only if the working tree is clean (checked
    first)" — pulling over uncommitted changes on a machine an agent is trying
    to repair turns one incident into two. The check is performed here rather
    than trusted to the caller.

    This tool shells out to ``git`` with a fixed argument vector and never
    through a shell, so there is no command string for a parameter to escape
    into (§1.3.1). A fixed argv is not enough on its own — git itself parses a
    leading "-" as an option — so ``remote`` and ``branch`` are restricted to
    plain names, "--" ends option parsing, and the repository must be on the
    operator's allowlist.
    """

    spec = ToolSpec(
        name="git_pull",
        kind=ToolKind.WRITE,
        description=(
            "Pull the latest commits for a target repository. Refuses to run if the "
            "working tree has uncommitted changes."
        ),
        input_schema=GitPullInput,
        requires_approval=True,
        timeout_seconds=60,
    )

    async def _git(self, repo: Path, *args: str) -> tuple[int, str, str]:
        """Run a git command with a fixed argument vector.

        Args:
            repo: Repository working directory.
            *args: Git arguments, passed as a list, never through a shell.

        Returns:
            A tuple of (return code, stdout, stderr).
        """
        process = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            str(repo),
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        return (
            process.returncode or 0,
            stdout.decode("utf-8", errors="replace").strip(),
            stderr.decode("utf-8", errors="replace").strip(),
        )

    async def run_impl(self, params: GitPullInput) -> dict[str, typing.Any]:
        """Pull the repository after confirming the working tree is clean."""
        # Allowlist first: a path outside it is refused before anything about it
        # — even whether it exists — is examined.
        repo = _check_repo_allowed(Path(params.repo_path), get_settings().allowed_git_repos)
        if not repo.is_dir():
            raise ValueError(f"Repository path '{params.repo_path}' does not exist")
        if not (repo / ".git").exists():
            raise ValueError(f"Path '{params.repo_path}' is not a git repository")

        # §10.3: refuse to pull over local modifications.
        code, stdout, stderr = await self._git(repo, "status", "--porcelain")
        if code != 0:
            raise RuntimeError(f"git status failed: {stderr or stdout}")
        if stdout:
            raise RuntimeError(
                f"Working tree is not clean; refusing to pull. Uncommitted changes:\n{stdout}"
            )

        code, before, stderr = await self._git(repo, "rev-parse", "HEAD")
        if code != 0:
            raise RuntimeError(f"git rev-parse failed: {stderr or before}")

        # "--" ends option parsing: even a value that slipped past validation
        # is read as a repository name, never as an option.
        pull_args = ["pull", "--ff-only", "--", params.remote]
        if params.branch:
            pull_args.append(params.branch)

        code, stdout, stderr = await self._git(repo, *pull_args)
        if code != 0:
            raise RuntimeError(f"git pull failed: {stderr or stdout}")

        code, after, _ = await self._git(repo, "rev-parse", "HEAD")

        return {
            "repo_path": str(repo),
            "remote": params.remote,
            "branch": params.branch,
            "commit_before": before,
            "commit_after": after,
            "changed": before != after,
            "output": stdout,
        }
