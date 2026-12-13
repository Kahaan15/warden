"""Async SQLAlchemy engine and session management.

Provides:
  - ``init_engine()`` / ``dispose_engine()`` for lifespan management
  - ``get_session()`` as a FastAPI dependency yielding async sessions
  - ``check_connection()`` for health-check probes without raising
  - SQLite pragmas (WAL mode, foreign keys) set on every connection

Design decisions:
  - Async via ``aiosqlite`` for runtime queries (§20: async for I/O)
  - Engine is created during lifespan, not at import time (testability)
  - Session commits on success, rolls back on exception (no bare except)
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.observability.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

logger = get_logger(__name__)

# Module-level state, set during lifespan startup via init_engine()
_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


async def init_engine(db_path: Path) -> AsyncEngine:
    """Create and return an async SQLAlchemy engine for SQLite.

    Creates parent directories for the database file if they don't exist.
    Enables WAL mode and foreign keys on every new connection.

    Args:
        db_path: Path to the SQLite database file.

    Returns:
        The initialized async engine.
    """
    global _engine, _session_factory

    db_path.parent.mkdir(parents=True, exist_ok=True)

    _engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        echo=False,
    )

    # Set SQLite pragmas on every raw DBAPI connection
    @event.listens_for(_engine.sync_engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn: typing.Any, connection_record: object) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        # Wait for a competing writer instead of failing at once. SQLite allows
        # one writer at a time, and a background investigation commits while
        # API requests are writing too.
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)

    logger.info("db.engine_initialized", db_path=str(db_path))
    return _engine


async def dispose_engine() -> None:
    """Dispose the engine on shutdown. Safe to call if engine is None."""
    global _engine, _session_factory

    if _engine is not None:
        await _engine.dispose()
        logger.info("db.engine_disposed")
        _engine = None
        _session_factory = None


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the session factory, for work that outlives a single request.

    A background investigation must not borrow a request's session: the request
    ends long before the investigation does. It opens its own sessions instead.

    Raises:
        RuntimeError: If the engine has not been initialized.
    """
    if _session_factory is None:
        raise RuntimeError("Database not initialized. Call init_engine() during app lifespan.")
    return _session_factory


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency: yield an async session per request.

    Commits on success, rolls back on exception. Raises ``RuntimeError``
    if the engine has not been initialized via ``init_engine()``.
    """
    if _session_factory is None:
        raise RuntimeError("Database not initialized. Call init_engine() during app lifespan.")

    async with _session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def check_connection() -> bool:
    """Check if the database is accessible.

    Returns True if a ``SELECT 1`` succeeds, False otherwise.
    Never raises — suitable for health-check endpoints.
    """
    if _session_factory is None:
        return False
    try:
        async with _session_factory() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        logger.warning("db.connection_check_failed", exc_info=True)
        return False
