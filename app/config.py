"""Warden configuration — single, env-driven config object.

Every configurable value lives here. No ``os.getenv()`` scattered across modules.
Uses pydantic-settings for validation and .env file loading.
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    """Runtime environment — controls logging format, debug behavior, etc."""

    DEVELOPMENT = "development"
    PRODUCTION = "production"


DEFAULT_API_TOKEN = "changeme-in-production"


class WardenSettings(BaseSettings):
    """Application-wide settings, loaded from environment variables.

    All variables are prefixed with ``WARDEN_`` in the environment.
    A ``.env`` file in the working directory is loaded automatically if present.
    """

    model_config = SettingsConfigDict(
        env_prefix="WARDEN_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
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

    # Hosts check_dependency_health may probe (§17.2). It is the only tool that
    # reaches outside the Docker socket, so the container-prefix allowlist does
    # not cover it; without this an LLM reading untrusted logs could steer an
    # autonomous read tool at arbitrary internal endpoints.
    allowed_health_hosts: tuple[str, ...] = (
        "localhost",
        "127.0.0.1",
        "target_backend-api",
        "target_worker",
        "target_postgres",
        "target_redis",
        "host.docker.internal",
    )

    # Declared health endpoints of the target services, shown to the Planner and
    # Verifier with the check_dependency_health tool. Without them a model guesses
    # URLs: in a live run the Verifier probed a non-existent ":8000/api/check_db",
    # got a connection error, and recorded a fix that had worked as failed.
    # The default suits running Warden on the host; the container deployment
    # overrides it with service-name URLs (infra/docker-compose.yml).
    health_endpoints: dict[str, str] = {
        "target_backend-api": "http://localhost:8080/health",
    }

    # Repositories git_pull may update (§10.3). Empty refuses every path: an
    # approved token alone must not be able to point a pull at any directory on
    # the host. Entries are compared after resolving symlinks and "..".
    allowed_git_repos: tuple[str, ...] = ()

    # ── Auth (§17.2) ─────────────────────────────────────────
    api_token: str = DEFAULT_API_TOKEN
    approval_ttl_seconds: int = Field(default=900, ge=10, le=86400)

    # ── LLM (Week 4+ — used by agent layer) ──────────────────
    llm_model: str = "ollama:qwen2.5:7b"
    llm_base_url: str = "http://localhost:11434/v1"

    # A chat model is not an embedding model. The audit found the embedding
    # request being sent with the full chat-model identifier (prefix included),
    # which always failed and silently fell back to a word-hash vector — so
    # "semantic similarity" was lexical overlap (§11.2).
    embedding_model: str = "nomic-embed-text"
    llm_timeout: int = Field(default=120, ge=10, le=600)
    max_investigation_steps: int = Field(default=15, ge=3, le=50)
    confidence_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    escalation_threshold: float = Field(default=0.4, ge=0.0, le=1.0)

    # Fix → verify cycles allowed before escalating (§12.1: "max fix attempts
    # exceeded"). 3 means one initial fix and two loop-backs.
    max_fix_attempts: int = Field(default=3, ge=1, le=10)

    # Run investigations automatically: start one when an incident is created,
    # resume one after a failed verification loops back, and pick up incidents
    # left mid-flight by a restart (§19.2). Disable only to drive the state
    # machine by hand, as the Week 3 harness and the unit tests do.
    auto_investigate: bool = True

    @model_validator(mode="after")
    def _reject_default_token_in_production(self) -> "WardenSettings":
        """Refuse to run in production with the placeholder API token (§17.2).

        A from-scratch project shipping with a default credential is the exact
        avoidable red flag the Bible calls out. Development keeps the default so
        local runs and tests stay frictionless.
        """
        if self.env is Environment.PRODUCTION and self.api_token == DEFAULT_API_TOKEN:
            raise ValueError(
                "WARDEN_API_TOKEN is still the default placeholder. "
                "Set a real token before running with WARDEN_ENV=production."
            )
        return self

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
