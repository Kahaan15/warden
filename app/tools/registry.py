
from app.tools.base import BaseTool, ToolSpec
from app.tools.docker_client import DockerClientWrapper


class ToolNotFoundError(KeyError):
    """Raised when a requested tool is not found in the registry."""

    def __init__(self, name: str):
        super().__init__(f"Tool '{name}' is not registered in the allowlist.")
        self.name = name


class ToolRegistry:
    """Explicit allowlist of permitted execution tools.

    Design Principle #1: The registry is static and non-dynamic.
    Only tools registered explicitly at startup are accessible.
    """

    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        """Register a tool instance in the allowlist."""
        name = tool.spec.name
        if name in self._tools:
            raise ValueError(f"Tool '{name}' is already registered.")
        self._tools[name] = tool

    def get(self, name: str) -> BaseTool:
        """Retrieve a registered tool by its name."""
        if name not in self._tools:
            raise ToolNotFoundError(name)
        return self._tools[name]

    def list_tools(self) -> list[ToolSpec]:
        """Return specifications of all registered tools."""
        return [tool.spec for tool in self._tools.values()]

    def list_read_tools(self) -> list[ToolSpec]:
        """Return specifications of registered read tools."""
        return [tool.spec for tool in self._tools.values() if tool.spec.kind == "read"]

    def list_write_tools(self) -> list[ToolSpec]:
        """Return specifications of registered write tools."""
        return [tool.spec for tool in self._tools.values() if tool.spec.kind == "write"]


def create_registry(docker_client: DockerClientWrapper) -> ToolRegistry:
    """Create and populate a ToolRegistry with all allowed tools."""
    from app.tools.read.containers import ListContainersTool
    from app.tools.read.deploys import GetRecentDeploysTool
    from app.tools.read.disk import GetDiskUsageTool
    from app.tools.read.health import CheckDependencyHealthTool
    from app.tools.read.logs import GetContainerLogsTool
    from app.tools.read.metrics import GetContainerStatsTool
    from app.tools.write.git_pull import GitPullTool
    from app.tools.write.prune import DockerPruneTool
    from app.tools.write.restart import RestartContainerTool
    from app.tools.write.restart_service import RestartServiceTool

    registry = ToolRegistry()

    # Read tools
    registry.register(ListContainersTool(docker_client))
    registry.register(GetContainerLogsTool(docker_client))
    registry.register(GetContainerStatsTool(docker_client))
    registry.register(CheckDependencyHealthTool())
    registry.register(GetRecentDeploysTool(docker_client))
    registry.register(GetDiskUsageTool(docker_client))

    # Write tools (stubs for Week 2)
    registry.register(RestartContainerTool(docker_client))
    registry.register(RestartServiceTool(docker_client))
    registry.register(DockerPruneTool(docker_client))
    registry.register(GitPullTool())

    return registry
