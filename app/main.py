"""FastAPI app factory and lifespan hooks.

This is the composition root — it assembles the application from its parts,
it doesn't implement business logic. Everything interesting happens in the
modules it imports.

Usage::

    # Development:
    uvicorn app.main:create_app --factory --reload

    # Production (via Dockerfile CMD):
    uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI

from app.api.errors import register_error_handlers
from app.api.router import api_router
from app.config import get_settings
from app.db.models import Base
from app.db.session import dispose_engine, get_session_factory, init_engine
from app.observability.logging import get_logger, setup_logging

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan: startup and shutdown hooks.

    Startup:
      1. Configure structured logging (§15 — before anything else logs)
      2. Initialize the async SQLAlchemy engine and create tables (idempotent)
      3. Connect to Docker and build the tool registry
      4. Start the investigation runner and resume interrupted incidents

    Shutdown:
      1. Cancel in-flight investigations (they resume on the next start)
      2. Dispose the database engine and close the Docker client
    """
    settings = get_settings()

    # 1. Logging first — everything after this can log structured events
    setup_logging(settings.env, settings.log_level)
    logger = get_logger("warden.main")

    logger.info(
        "warden.starting",
        env=settings.env.value,
        api_host=settings.api_host,
        api_port=settings.api_port,
        db_path=str(settings.db_path),
    )

    # 2. Database
    engine = await init_engine(settings.db_path)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("warden.database_ready", tables=list(Base.metadata.tables.keys()))

    # 3. Docker Client and Registry
    from app.tools.docker_client import DockerClientWrapper
    from app.tools.registry import create_registry

    docker_client = DockerClientWrapper(
        base_url=settings.docker_base_url,
        managed_prefix=settings.managed_container_prefix,
    )
    try:
        await docker_client.connect()
        logger.info("warden.docker_ready", base_url=settings.docker_base_url)
    except Exception as e:
        logger.warning(
            "warden.docker_failed_to_connect",
            error=str(e),
            base_url=settings.docker_base_url,
            message="Proceeding in degraded state (expected for offline tests/local dev).",
        )

    app.state.docker_client = docker_client
    app.state.registry = create_registry(docker_client)

    # 4. Background investigations (§5.2). Anything a previous process left
    # mid-investigation is resumed from its last persisted state (§19.2).
    from app.orchestrator.runner import InvestigationRunner

    runner = InvestigationRunner(get_session_factory(), app.state.registry)
    app.state.runner = runner
    if settings.auto_investigate:
        await runner.resume_interrupted()

    logger.info("warden.started", auto_investigate=settings.auto_investigate)

    yield

    # Shutdown — stop investigations before the engine they write to goes away.
    logger.info("warden.shutting_down")
    await runner.shutdown()
    await dispose_engine()
    try:
        await docker_client.close()
    except Exception as e:
        logger.warning("warden.docker_shutdown_failed", error=str(e))
    logger.info("warden.stopped")


def create_app() -> FastAPI:
    """App factory — returns a fully configured FastAPI instance.

    Uses the factory pattern (not module-level ``app = FastAPI()``) so tests
    can create isolated app instances with overridden dependencies.
    """
    app = FastAPI(
        title="Warden",
        description=("Autonomous AI SRE for Docker infrastructure, exposed as an MCP server."),
        version="0.1.0",
        lifespan=lifespan,
    )

    # One documented error shape for every failure (§7.4).
    register_error_handlers(app)

    app.include_router(api_router)

    from prometheus_client import make_asgi_app

    app.mount("/metrics", make_asgi_app())

    return app
