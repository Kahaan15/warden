import asyncio
from collections.abc import AsyncGenerator, Generator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

import app.db.session as session_module
from app.config import Environment, WardenSettings, get_settings
from app.db.models import Base
from app.main import create_app


@pytest.fixture(scope="session")
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    """Create an instance of the default event loop for the session."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()

@pytest.fixture
def test_settings(tmp_path: Path) -> WardenSettings:
    """Test configuration setting pointing to a temp db."""
    db_file = tmp_path / "test_warden.db"
    settings = WardenSettings(
        env=Environment.DEVELOPMENT,
        log_level="DEBUG",
        db_path=db_file,
        api_host="127.0.0.1",
        api_port=8001,
        api_token="test-token"
    )
    return settings

@pytest.fixture
async def test_engine(test_settings: WardenSettings) -> AsyncGenerator[AsyncEngine, None]:
    """Create a temporary SQLite engine, runs migrations, and disposes after test."""
    # Override get_settings to return test settings
    def override_settings() -> WardenSettings:
        return test_settings

    # Store old function
    old_get_settings = get_settings
    # Clear cache and override
    get_settings.cache_clear()
    import app.config as config_module
    import app.main as main_module
    config_module.get_settings = override_settings  # type: ignore[assignment]
    main_module.get_settings = override_settings  # type: ignore[assignment,attr-defined]

    # Initialize the engine in the session module
    engine = await session_module.init_engine(test_settings.db_path)

    # Create tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    yield engine

    # Dispose engine
    await session_module.dispose_engine()

    # Restore settings function
    config_module.get_settings = old_get_settings
    main_module.get_settings = old_get_settings  # type: ignore[attr-defined]
    get_settings.cache_clear()

@pytest.fixture
async def test_app(test_engine: AsyncEngine) -> AsyncGenerator[FastAPI, None]:
    """Create a FastAPI app instance and run its lifespan."""
    app = create_app()
    async with app.router.lifespan_context(app):
        yield app

@pytest.fixture
async def client(test_app: FastAPI) -> AsyncGenerator[AsyncClient, None]:
    """HTTPX async client for testing health endpoints."""
    # ASGITransport triggers lifespan context on entering the client
    async with AsyncClient(
        transport=ASGITransport(app=test_app),
        base_url="http://test"
    ) as ac:
        yield ac


@pytest.fixture
async def test_session(test_engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    """Provide an async session bound to the temporary database engine."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        yield session
        await session.commit()

