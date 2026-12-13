import typing
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel

from app.tools.base import BaseTool, ToolKind, ToolSpec
from app.tools.registry import ToolNotFoundError, ToolRegistry, create_registry


class RegistryInput(BaseModel):
    pass


class DummyTool(BaseTool):
    spec = ToolSpec(
        name="test_tool",
        kind=ToolKind.READ,
        description="A test tool.",
        input_schema=RegistryInput,
        requires_approval=False,
    )

    async def run_impl(self, params: RegistryInput) -> dict[str, typing.Any]:
        return {}


def test_registry_register_and_get() -> None:
    registry = ToolRegistry()
    tool = DummyTool()
    registry.register(tool)

    # Fetch tool
    assert registry.get("test_tool") is tool

    # Get unknown tool raises error
    with pytest.raises(ToolNotFoundError):
        registry.get("unknown_tool")


def test_registry_prevents_duplicate_registration() -> None:
    registry = ToolRegistry()
    tool1 = DummyTool()
    tool2 = DummyTool()
    registry.register(tool1)

    with pytest.raises(ValueError, match="already registered"):
        registry.register(tool2)


def test_registry_listing_and_filtering() -> None:
    registry = ToolRegistry()
    read_tool = DummyTool()

    class WriteDummy(BaseTool):
        spec = ToolSpec(
            name="write_tool",
            kind=ToolKind.WRITE,
            description="Write tool.",
            input_schema=RegistryInput,
            requires_approval=True,
        )

        async def run_impl(self, params: RegistryInput) -> dict[str, typing.Any]:
            return {}

    write_tool = WriteDummy()
    registry.register(read_tool)
    registry.register(write_tool)

    # General list
    all_specs = registry.list_tools()
    assert len(all_specs) == 2
    names = {s.name for s in all_specs}
    assert "test_tool" in names
    assert "write_tool" in names

    # Filtered lists
    read_specs = registry.list_read_tools()
    assert len(read_specs) == 1
    assert read_specs[0].name == "test_tool"

    write_specs = registry.list_write_tools()
    assert len(write_specs) == 1
    assert write_specs[0].name == "write_tool"


def test_create_registry_factory() -> None:
    mock_docker_client = MagicMock()
    registry = create_registry(mock_docker_client)

    # Verify standard tools are present
    list_containers = registry.get("list_containers")
    assert list_containers is not None
    assert list_containers.spec.kind == ToolKind.READ

    restart_container = registry.get("restart_container")
    assert restart_container is not None
    assert restart_container.spec.kind == ToolKind.WRITE
    assert restart_container.spec.requires_approval is True

    restart_service = registry.get("restart_service")
    assert restart_service is not None
    assert restart_service.spec.kind == ToolKind.WRITE
    assert restart_service.spec.requires_approval is True


def test_literal_tool_names_match_registry() -> None:
    """The Literal tool-name allowlist must match what create_registry registers.

    ``app/tools/names.py`` duplicates the tool names so agent schemas can reject
    an out-of-allowlist name at validation time (§10.2). This test is what keeps
    that duplication honest — add a tool without updating names.py and it fails.
    """
    from unittest.mock import MagicMock

    from app.tools.names import READ_TOOL_NAMES, WRITE_TOOL_NAMES
    from app.tools.registry import create_registry

    registry = create_registry(MagicMock())

    assert sorted(READ_TOOL_NAMES) == sorted(s.name for s in registry.list_read_tools())
    assert sorted(WRITE_TOOL_NAMES) == sorted(s.name for s in registry.list_write_tools())


def test_tool_input_schema_map_covers_registry() -> None:
    """Every registered tool has an entry in TOOL_INPUT_SCHEMAS."""
    from unittest.mock import MagicMock

    from app.tools.registry import create_registry
    from app.tools.schemas import TOOL_INPUT_SCHEMAS

    registry = create_registry(MagicMock())

    for spec in registry.list_tools():
        assert spec.name in TOOL_INPUT_SCHEMAS, f"{spec.name} missing from TOOL_INPUT_SCHEMAS"
        assert TOOL_INPUT_SCHEMAS[spec.name] is spec.input_schema
