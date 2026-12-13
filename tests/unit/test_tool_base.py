import typing

from pydantic import BaseModel

from app.tools.base import BaseTool, ToolKind, ToolSpec, authorized_write


class ToolBaseDummyInput(BaseModel):
    param: str


class DummyReadTool(BaseTool):
    spec = ToolSpec(
        name="dummy_read",
        kind=ToolKind.READ,
        description="A dummy read tool.",
        input_schema=ToolBaseDummyInput,
        requires_approval=True,  # Should be auto-corrected to False
    )

    async def run_impl(self, params: ToolBaseDummyInput) -> dict[str, typing.Any]:
        return {"param_received": params.param}


class DummyWriteTool(BaseTool):
    spec = ToolSpec(
        name="dummy_write",
        kind=ToolKind.WRITE,
        description="A dummy write tool.",
        input_schema=ToolBaseDummyInput,
        requires_approval=False,  # Should be auto-corrected to True
    )

    async def run_impl(self, params: ToolBaseDummyInput) -> dict[str, typing.Any]:
        if params.param == "fail":
            raise ValueError("explicit failure")
        return {"param_received": params.param}


def test_tool_spec_requires_approval_enforcement() -> None:
    """Verify thatrequires_approval is locked to ToolKind upon subclassing."""
    assert DummyReadTool.spec.requires_approval is False
    assert DummyWriteTool.spec.requires_approval is True


async def test_tool_successful_run() -> None:
    """Verify BaseTool run timing and success data collection."""
    tool = DummyReadTool()
    res = await tool.run(ToolBaseDummyInput(param="hello"))
    assert res.success is True
    assert res.data == {"param_received": "hello"}
    assert res.error is None
    assert res.duration_ms >= 0


async def test_tool_failed_run() -> None:
    """Verify BaseTool run captures execution failures gracefully.

    Runs inside an authorized context because this is a write tool; the gate
    itself is covered by tests/unit/test_approval_gate.py.
    """
    tool = DummyWriteTool()
    with authorized_write(tool.spec.name):
        res = await tool.run(ToolBaseDummyInput(param="fail"))
    assert res.success is False
    assert res.data == {}
    assert res.error == "explicit failure"
    assert res.duration_ms >= 0


async def test_write_tool_outside_authorized_context_is_refused() -> None:
    """A write tool run with no authorization never reaches run_impl (§10.4)."""
    tool = DummyWriteTool()

    res = await tool.run(ToolBaseDummyInput(param="ok"))

    assert res.success is False
    assert "without an approval gate" in (res.error or "")


async def test_tool_invalid_param_type() -> None:
    """Verify typecheck on run parameters."""
    tool = DummyReadTool()

    class WrongInput(BaseModel):
        other: int

    res = await tool.run(WrongInput(other=42))
    assert res.success is False
    assert "Invalid parameter type" in str(res.error)
