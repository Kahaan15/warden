"""Repeatable failure injection scenarios for SRE chaos engineering (§18, Week 8)."""

import os
import subprocess
from abc import ABC, abstractmethod

import httpx

BACKEND_API_PATH = os.path.abspath("infra/target/backend-api/main.py")


def is_docker_available() -> bool:
    """Check if the Docker daemon is running and accessible."""
    try:
        res = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=3)
        return res.returncode == 0
    except Exception:
        return False


class BaseScenario(ABC):
    """Abstract base class representing a chaos engineering failure scenario."""

    @property
    @abstractmethod
    def expected_root_cause(self) -> str:
        """The expected root cause explanation that Warden should identify."""
        pass

    @property
    @abstractmethod
    def scenario_name(self) -> str:
        """The identifier name of the scenario."""
        pass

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
                "infra/docker-compose.target.yml",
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
                "infra/docker-compose.target.yml",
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
                "infra/docker-compose.target.yml",
                "start",
                "target_postgres",
            ],
            check=True,
            capture_output=True,
        )


class BadDeployScenario(BaseScenario):
    """Simulates a broken deployment by injecting startup crash logic into main.py."""

    scenario_name = "bad_deploy"
    expected_root_cause = (
        "Application startup failure due to syntax error or crash in "
        "deployment code"
    )

    def __init__(self) -> None:
        self.backup_content: str | None = None

    async def inject(self) -> None:
        # Load backup
        if os.path.exists(BACKEND_API_PATH):
            with open(BACKEND_API_PATH) as f:
                self.backup_content = f.read()

            # Inject syntax error / runtime crash at start of file
            lines = self.backup_content.splitlines()
            # Insert error right after imports
            lines.insert(6, "raise RuntimeError('Deliberate Bad Deploy Crash')")
            with open(BACKEND_API_PATH, "w") as f:
                f.write("\n".join(lines))

        if not is_docker_available():
            print("[MOCK] Injecting Bad Deploy (mock mode)")
            return

        print("[INFO] Restarting target backend container with broken deployment...")
        # Force compose build and restart
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                "infra/docker-compose.target.yml",
                "up",
                "-d",
                "--build",
                "target_backend-api",
            ],
            check=True,
            capture_output=True,
        )

    async def clean(self) -> None:
        if self.backup_content and os.path.exists(BACKEND_API_PATH):
            with open(BACKEND_API_PATH, "w") as f:
                f.write(self.backup_content)

        if not is_docker_available():
            print("[MOCK] Cleaning Bad Deploy (mock mode)")
            return

        print("[INFO] Rebuilding target backend container with restored code...")
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                "infra/docker-compose.target.yml",
                "up",
                "-d",
                "--build",
                "target_backend-api",
            ],
            check=True,
            capture_output=True,
        )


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
    """Simulates latency degradation / slow response times on target health endpoint."""

    scenario_name = "slow_death"
    expected_root_cause = "Latency spike / gradual slow death degradation on backend healthchecks"

    def __init__(self) -> None:
        self.backup_content: str | None = None

    async def inject(self) -> None:
        if os.path.exists(BACKEND_API_PATH):
            with open(BACKEND_API_PATH) as f:
                self.backup_content = f.read()

            # Inject a sleep command directly into the healthcheck route
            sleep_injected = (
                "def health_check(response: Response):\n"
                "    import time\n"
                "    time.sleep(5)  # Latency simulation"
            )
            modified = self.backup_content.replace(
                "def health_check(response: Response):", sleep_injected
            )
            with open(BACKEND_API_PATH, "w") as f:
                f.write(modified)

        if not is_docker_available():
            print("[MOCK] Injecting Slow Death latency (mock mode)")
            return

        print("[INFO] Restarting target backend to apply slow death latency...")
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                "infra/docker-compose.target.yml",
                "up",
                "-d",
                "--build",
                "target_backend-api",
            ],
            check=True,
            capture_output=True,
        )

    async def clean(self) -> None:
        if self.backup_content and os.path.exists(BACKEND_API_PATH):
            with open(BACKEND_API_PATH, "w") as f:
                f.write(self.backup_content)

        if not is_docker_available():
            print("[MOCK] Cleaning Slow Death latency (mock mode)")
            return

        print("[INFO] Restoring target backend to clean code...")
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                "infra/docker-compose.target.yml",
                "up",
                "-d",
                "--build",
                "target_backend-api",
            ],
            check=True,
            capture_output=True,
        )


def get_scenario(name: str) -> BaseScenario:
    """Retrieve failure scenario instance by its name identifier."""
    scenarios = {
        "oom_kill": OomKillScenario,
        "dependency_outage": DependencyOutageScenario,
        "bad_deploy": BadDeployScenario,
        "disk_pressure": DiskPressureScenario,
        "slow_death": SlowDeathScenario,
    }
    if name not in scenarios:
        raise ValueError(f"Unknown scenario: {name}")
    return scenarios[name]()
