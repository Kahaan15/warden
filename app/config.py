"""Warden configuration — single, env-driven config object.

Every configurable value lives here. No ``os.getenv()`` scattered across modules.
Uses pydantic-settings for validation and .env file loading.
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    """Runtime environment — controls logging format, debug behavior, etc."""

    DEVELOPMENT = "development"
    PRODUCTION = "production"


class WardenSettings(BaseSettings):
    """Application-wide settings, loaded from environment variables.

    All variables are prefixed with ``WARDEN_`` in the environment.
    A ``.env`` file in the working directory is loaded automatically if present.
    """

    model_config = SettingsConfigDict(
        env_prefix="WARDEN_",
        env_file=".env",
        env_file_encoding="utf-8",
    )

    # ── Core ─────────────────────────────────────────────────
    env: Environment = Environment.DEVELOPMENT
    log_level: str = Field(default="INFO", pattern=r"^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$")
    db_path: Path = Path("./data/warden.db")
    api_host: str = "0.0.0.0"
    api_port: int = Field(default=8000, ge=1, le=65535)

    # ── Docker (Week 2+ — used by tool layer) ────────────────
    docker_socket: str = "/var/run/docker.sock"
    managed_container_prefix: str = "target_"

    # ── Auth (§17.2) ─────────────────────────────────────────
    api_token: str = "changeme-in-production"
    approval_ttl_seconds: int = Field(default=900, ge=10, le=86400)

    # ── LLM (Week 4+ — used by agent layer) ──────────────────
    llm_model: str = "ollama:qwen2.5:7b"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_timeout: int = Field(default=120, ge=10, le=600)
    max_investigation_steps: int = Field(default=15, ge=3, le=50)
    confidence_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    escalation_threshold: float = Field(default=0.4, ge=0.0, le=1.0)

    @property
    def docker_base_url(self) -> str:
        """Returns the base URL for Docker connection, dynamically detecting OS."""
        import sys
        if self.docker_socket.startswith(("unix://", "npipe://", "http://", "https://")):
            return self.docker_socket
        if sys.platform == "win32":
            return "npipe:////./pipe/docker_engine"
        return f"unix://{self.docker_socket}"


@lru_cache(maxsize=1)
def get_settings() -> WardenSettings:
    """Return a cached settings instance.

    Uses ``lru_cache`` so the settings object is created once and reused.
    In tests, call ``get_settings.cache_clear()`` before overriding.
    """
    return WardenSettings()
