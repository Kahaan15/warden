import typing

import aiodocker

from app.observability.logging import get_logger

logger = get_logger(__name__)


class ContainerNotManagedError(ValueError):
    """Raised when a container action is requested outside the managed prefix."""

    def __init__(self, container_name: str, prefix: str):
        super().__init__(
            f"Container '{container_name}' does not start with the required "
            f"managed prefix '{prefix}' and cannot be targeted."
        )
        self.container_name = container_name
        self.prefix = prefix


class DockerClientWrapper:
    """Async wrapper around aiodocker that enforces target prefix validation."""

    def __init__(self, base_url: str, managed_prefix: str):
        self.base_url = base_url
        self.managed_prefix = managed_prefix
        self.client: typing.Any = None

    async def connect(self) -> None:
        """Initialize the underlying aiodocker client connection."""
        if self.client is None:
            logger.info("docker.connecting", url=self.base_url, prefix=self.managed_prefix)
            client: typing.Any = aiodocker.Docker(url=self.base_url)
            # Sanity check by pinging
            await client.system.version()
            self.client = client
            logger.info("docker.connected")

    async def close(self) -> None:
        """Close the underlying aiodocker client connection."""
        if self.client is not None:
            logger.info("docker.disconnecting")
            await self.client.close()
            self.client = None
            logger.info("docker.disconnected")

    def _validate_container_name(self, name: str) -> None:
        """Enforce the security boundary: raise if name doesn't start with prefix."""
        clean_name = name.lstrip("/")
        if not clean_name.startswith(self.managed_prefix):
            raise ContainerNotManagedError(name, self.managed_prefix)

    def _get_client(self) -> typing.Any:
        """Helper to get client or raise if not connected."""
        if self.client is None:
            raise RuntimeError("DockerClientWrapper is not connected. Call connect() first.")
        return self.client

    async def list_containers(self, all_containers: bool = True) -> list[dict[str, typing.Any]]:
        """List all containers that match the managed prefix."""
        client = self._get_client()
        containers = await client.containers.list(all=all_containers)

        result = []
        for container in containers:
            inspect_data = await container.show()
            name = inspect_data.get("Name", "").lstrip("/")
            if name.startswith(self.managed_prefix):
                result.append(inspect_data)
        return result

    async def get_container_logs(
        self,
        container_name: str,
        tail: int = 100,
        since: str | None = None,
        grep: str | None = None,
    ) -> list[str]:
        """Fetch logs for a managed container, optionally filtered by grep."""
        self._validate_container_name(container_name)
        client = self._get_client()

        container = await client.containers.get(container_name)

        params: dict[str, typing.Any] = {
            "stdout": True,
            "stderr": True,
            "tail": tail,
            "follow": False,
        }
        if since:
            params["since"] = since

        raw_logs = await container.log(**params)

        logs = []
        for log_line in raw_logs:
            line = log_line.strip()
            if grep:
                if grep in line:
                    logs.append(line)
            else:
                logs.append(line)
        return logs

    async def get_container_stats(self, container_name: str) -> dict[str, typing.Any]:
        """Fetch a single stats snapshot for a managed container."""
        self._validate_container_name(container_name)
        client = self._get_client()

        container = await client.containers.get(container_name)
        stats_list = await container.stats(stream=False)
        if not stats_list:
            raise ValueError(f"No stats returned for container {container_name}")
        return typing.cast("dict[str, typing.Any]", stats_list[0])

    async def inspect_container(self, container_name: str) -> dict[str, typing.Any]:
        """Inspect a managed container."""
        self._validate_container_name(container_name)
        client = self._get_client()
        container = await client.containers.get(container_name)
        return typing.cast("dict[str, typing.Any]", await container.show())

    async def system_df(self) -> dict[str, typing.Any]:
        """Call system df endpoint."""
        client = self._get_client()
        try:
            # system/df is supported by custom API calls on aiodocker Docker class
            res = await client.get("system/df")
            return typing.cast("dict[str, typing.Any]", res)
        except Exception as e:
            logger.warning("docker.system_df_failed", error=str(e))
            return {}

    async def restart_container(self, container_name: str) -> dict[str, typing.Any]:
        """Restart a managed container."""
        self._validate_container_name(container_name)
        client = self._get_client()
        container = await client.containers.get(container_name)
        await container.restart()
        return {"status": "restarted", "container_name": container_name}

    async def restart_service(self, service_name: str) -> dict[str, typing.Any]:
        """Restart a Compose-level service (restarts all matching containers)."""
        client = self._get_client()
        containers = await client.containers.list(all=True)
        restarted_containers = []

        for container in containers:
            inspect_data = await container.show()
            name = inspect_data.get("Name", "").lstrip("/")
            # Ensure name matches target prefix
            if not name.startswith(self.managed_prefix):
                continue

            config = inspect_data.get("Config", {}) or {}
            labels = config.get("Labels", {}) or {}
            compose_service = labels.get("com.docker.compose.service")

            is_match = (
                compose_service == service_name
                or f"_{service_name}_" in name
                or f"-{service_name}-" in name
            )
            if is_match:
                await container.restart()
                restarted_containers.append(name)

        if not restarted_containers:
            raise ValueError(
                f"No containers found matching service name '{service_name}' "
                f"under prefix '{self.managed_prefix}'"
            )

        return {
            "status": "restarted",
            "service_name": service_name,
            "containers": restarted_containers,
        }

    async def prune(
        self, prune_containers: bool = True, prune_images: bool = True
    ) -> dict[str, typing.Any]:
        """Reclaim unused disk space by pruning containers and images."""
        client = self._get_client()
        result = {}
        if prune_containers:
            try:
                res = await client.post("containers/prune")
                result["containers"] = res
            except Exception as e:
                logger.warning("docker.prune_containers_failed", error=str(e))
                result["containers_error"] = str(e)
        if prune_images:
            try:
                res = await client.post(
                    "images/prune", params={"filters": '{"dangling": ["true"]}'}
                )
                result["images"] = res
            except Exception as e:
                logger.warning("docker.prune_images_failed", error=str(e))
                result["images_error"] = str(e)
        return result
