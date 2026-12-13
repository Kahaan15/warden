"""Repeatable failure injection scenarios for SRE chaos engineering (§18, Week 8)."""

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


class BaseScenario(ABC):
    """Abstract base class representing a chaos engineering failure scenario."""

    #: Identifier used to select the scenario.
    scenario_name: ClassVar[str]
    #: The root cause Warden is expected to identify, compared by embedding
    #: similarity rather than string equality (§18.3).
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
        print("[INFO] OOM leak loop complete.")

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

    async def clean(self) -> None:
        if not is_docker_available():
            print("[MOCK] Cleaning Bad Deploy (mock mode)")
            return

        print("[INFO] Redeploying the healthy target backend...")
        recreate_backend("")


class DiskPressureScenario(BaseScenario):
    """Simulates high disk usage Rw limits on the backend container."""

    scenario_name = "disk_pressure"
    expected_root_cause = "High disk space pressure on container storage volume partition"

    async def inject(self) -> None:
        if not is_docker_available():
            print("[MOCK] Injecting Disk Pressure (mock mode)")
            return

        print("[INFO] Allocating a large file inside target backend to trigger disk pressure...")
        # Run dd inside container to write 300MB
        subprocess.run(
            [
                "docker",
                "exec",
                "target_backend-api",
                "dd",
                "if=/dev/zero",
                "of=/large_disk_leak.img",
                "bs=1M",
                "count=300",
            ],
            check=False,
            capture_output=True,
        )

    async def clean(self) -> None:
        if not is_docker_available():
            print("[MOCK] Cleaning Disk Pressure (mock mode)")
            return

        print("[INFO] Removing disk pressure leak file...")
        subprocess.run(
            ["docker", "exec", "target_backend-api", "rm", "-f", "/large_disk_leak.img"],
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
