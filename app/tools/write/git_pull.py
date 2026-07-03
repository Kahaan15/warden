import typing

from pydantic import BaseModel

from app.tools.base import BaseTool, ToolKind, ToolSpec


class GitPullInput(BaseModel):
    """Input parameters for git_pull tool (none required)."""


class GitPullTool(BaseTool):
    """Pull the latest code changes on target stack repo (stub for Week 2)."""

    spec = ToolSpec(
        name="git_pull",
        kind=ToolKind.WRITE,
        description="Pull the latest code changes from the repository (stub).",
        input_schema=GitPullInput,
        requires_approval=True,
    )

    async def run_impl(self, params: GitPullInput) -> dict[str, typing.Any]:
        return {
            "status": "skipped",
            "message": "Write tools require approval and are stubbed out for Week 2.",
        }
