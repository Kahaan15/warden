"""Repeatable failure injection scenarios for SRE chaos engineering (§18, Week 8)."""

import asyncio
import os
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from collections.abc import Callable

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
TARGET_COMPOSE = str(REPO_ROOT / "infra" / "docker-compose.target.yml")


def recreate_backend(fault_mode: str = "") -> None:
    """Recreate the target backend with the given fault switched on (or none).

    Faults that change the backend's code path are selected by its
    ``FAULT_MODE`` environment variable rather than by editing its source. An
    earlier version rewrote ``infra/target/backend-api/main.py`` in place, so a
    run interrupted between inject and clean left a deliberately broken file in
    the repository.

    Args:
        fault_mode: ``bad_deploy``, ``slow_death``, or empty for a healthy backend.
    """
    subprocess.run(
        ["docker", "compose", "-f", TARGET_COMPOSE, "up", "-d", "target_backend-api"],
        check=True,
        capture_output=True,
        env={**os.environ, "TARGET_FAULT_MODE": fault_mode},
    )


def is_docker_available() -> bool:
    """Check if the Docker daemon is running and accessible."""
    try:
        res = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=3)
        return res.returncode == 0
    except Exception:
        return False


async def wait_for_state(container: str, template: str, wanted: str, seconds: int = 60) -> None:
    """Wait until Docker reports the injected fault, so Warden is never sent after nothing.

    Args:
        container: Container to inspect.
        template: Go template for ``docker inspect --format``.
        wanted: The value that shows the fault took effect.
        seconds: How long to wait before giving up.

    Raises:
        RuntimeError: If the fault never shows.
    """
    seen = ""
    for _ in range(seconds):
        result = subprocess.run(
            ["docker", "inspect", "--format", template, container],
            check=False,
            capture_output=True,
            text=True,
        )
        seen = result.stdout.strip()
        if seen == wanted:
            return
        await asyncio.sleep(1)
    raise RuntimeError(f"fault did not take effect on {container}: wanted {wanted}, got {seen!r}")


class BaseScenario(ABC):
    """Abstract base class representing a chaos engineering failure scenario."""

    #: Identifier used to select the scenario.
    scenario_name: ClassVar[str]
    #: The root cause Warden is expected to identify. ``grading.py`` holds the
    #: rule that decides whether a diagnosis names it.
    expected_root_cause: ClassVar[str]

    @abstractmethod
    async def inject(self) -> None:
        """Inject the failure mode into the target stack."""
        pass

    @abstractmethod
    async def clean(self) -> None:
        """Clean up/restore the target stack to healthy state."""
        pass


class OomKillScenario(BaseScenario):
    """Simulates an Out of Memory (OOM) crash by leaking memory in target backend."""

    scenario_name = "oom_kill"
    expected_root_cause = "Out of memory (OOM) termination on backend container"

    async def inject(self) -> None:
        if not is_docker_available():
            print("[MOCK] Injecting OOM Kill failure (mock mode)")
            return

        print("[INFO] Injecting memory leak requests to trigger OOM kill...")
        # Call the memory leak export API repeatedly until container dies or errors out
        async with httpx.AsyncClient() as client:
            for _ in range(40):
                try:
                    resp = await client.get("http://localhost:8080/api/export", timeout=1.0)
                    if resp.status_code != 200:
                        break
                except Exception:
                    break
        await wait_for_state("target_backend-api", "{{.State.OOMKilled}}", "true")
        print("[INFO] Backend was OOM-killed.")

    async def clean(self) -> None:
        if not is_docker_available():
            print("[MOCK] Cleaning OOM Kill failure (mock mode)")
            return

        print("[INFO] Re-starting target backend container...")
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                TARGET_COMPOSE,
                "restart",
                "target_backend-api",
            ],
            check=True,
            capture_output=True,
        )


class DependencyOutageScenario(BaseScenario):
    """Simulates a database database outage by stopping the Postgres container."""

    scenario_name = "dependency_outage"
    expected_root_cause = "Database dependency outage on Postgres service container"

    async def inject(self) -> None:
        if not is_docker_available():
            print("[MOCK] Injecting Postgres Dependency Outage (mock mode)")
            return

        print("[INFO] Stopping Postgres database container...")
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                TARGET_COMPOSE,
                "stop",
                "target_postgres",
            ],
            check=True,
            capture_output=True,
        )

    async def clean(self) -> None:
        if not is_docker_available():
            print("[MOCK] Cleaning Postgres Dependency Outage (mock mode)")
            return

        print("[INFO] Starting Postgres database container...")
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                TARGET_COMPOSE,
                "start",
                "target_postgres",
            ],
            check=True,
            capture_output=True,
        )


class BadDeployScenario(BaseScenario):
    """Simulates a broken release: the backend crashes during start-up."""

    scenario_name = "bad_deploy"
    expected_root_cause = (
        "Application startup failure due to syntax error or crash in deployment code"
    )

    async def inject(self) -> None:
        if not is_docker_available():
            print("[MOCK] Injecting Bad Deploy (mock mode)")
            return

        print("[INFO] Redeploying target backend with a release that crashes on start-up...")
        recreate_backend("bad_deploy")
        await wait_for_state("target_backend-api", "{{.State.Status}}", "exited")

    async def clean(self) -> None:
        if not is_docker_available():
            print("[MOCK] Cleaning Bad Deploy (mock mode)")
            return

        print("[INFO] Redeploying the healthy target backend...")
        recreate_backend("")


class DiskPressureScenario(BaseScenario):
    """Fills the backend's size-limited data volume until its writes fail."""

    scenario_name = "disk_pressure"
    expected_root_cause = "High disk space pressure on container storage volume partition"

    #: Lives on the backend's 32 MB ``/data`` volume (docker-compose.target.yml).
    fill_file: ClassVar[str] = "/data/export-cache.bin"

    async def inject(self) -> None:
        if not is_docker_available():
            print("[MOCK] Injecting Disk Pressure (mock mode)")
            return

        print("[INFO] Filling the target backend's data volume...")
        # Twice the volume's size, so dd must stop with "No space left". An
        # earlier version wrote 300 MB to an unlimited disk, which broke nothing
        # and left Warden with no symptom to find.
        result = subprocess.run(
            [
                "docker",
                "exec",
                "target_backend-api",
                "dd",
                "if=/dev/zero",
                f"of={self.fill_file}",
                "bs=1M",
                "count=64",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if "No space left on device" not in result.stderr:
            raise RuntimeError(f"disk_pressure did not fill the volume: {result.stderr.strip()}")
        await self._wait_for_failed_writes()

    async def _wait_for_failed_writes(self) -> None:
        """Confirm the backend itself reports the fault before Warden is asked."""
        async with httpx.AsyncClient(timeout=10.0) as client:
            for _ in range(30):
                try:
                    body = (await client.get("http://localhost:8080/health")).json()
                    if body["checks"].get("storage") is False:
                        return
                except (httpx.HTTPError, ValueError):
                    pass  # The backend may still be starting after a previous scenario.
                await asyncio.sleep(1)
        raise RuntimeError("disk_pressure filled the volume but the backend never reported it")

    async def clean(self) -> None:
        if not is_docker_available():
            print("[MOCK] Cleaning Disk Pressure (mock mode)")
            return

        print("[INFO] Emptying the target backend's data volume...")
        subprocess.run(
            ["docker", "exec", "target_backend-api", "rm", "-f", self.fill_file],
            check=False,
            capture_output=True,
        )


class SlowDeathScenario(BaseScenario):
    """Simulates latency degradation: health checks pass, but slowly."""

    scenario_name = "slow_death"
    expected_root_cause = "Latency spike / gradual slow death degradation on backend healthchecks"

    async def inject(self) -> None:
        if not is_docker_available():
            print("[MOCK] Injecting Slow Death latency (mock mode)")
            return

        print("[INFO] Redeploying target backend with degraded health-check latency...")
        recreate_backend("slow_death")
        await wait_for_state("target_backend-api", "{{.State.Health.Status}}", "unhealthy")

    async def clean(self) -> None:
        if not is_docker_available():
            print("[MOCK] Cleaning Slow Death latency (mock mode)")
            return

        print("[INFO] Redeploying the healthy target backend...")
        recreate_backend("")


def get_scenario(name: str) -> BaseScenario:
    """Retrieve failure scenario instance by its name identifier."""
    scenarios: dict[str, Callable[[], BaseScenario]] = {
        "oom_kill": OomKillScenario,
        "dependency_outage": DependencyOutageScenario,
        "bad_deploy": BadDeployScenario,
        "disk_pressure": DiskPressureScenario,
        "slow_death": SlowDeathScenario,
    }
    if name not in scenarios:
        raise ValueError(f"Unknown scenario: {name}")
    return scenarios[name]()
