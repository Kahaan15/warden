# ADR 002: Async SQLAlchemy Runtime with Synchronous Alembic Migrations

## Status
Accepted

## Context
Warden needs to manage database access asynchronously during runtime to avoid blocking FastAPI's async event loop. However, database migrations are run as a CLI task during startup or deployment, where async execution is not required.

## Decision
We chose:
1. **Async SQLAlchemy** (using `sqlite+aiosqlite`) for runtime queries.
2. **Synchronous Alembic** (using `sqlite`) for running migrations.

## Consequences
- **Non-blocking I/O**: The FastAPI app maintains high concurrency, performing non-blocking I/O for database operations during active incident investigations.
- **Migration Simplicity**: Alembic migrations remain straightforward, utilizing the robust and mature synchronous migration patterns without the complexity of async Alembic setups.
- **Engine Swapping**: During migration execution, Alembic dynamically replaces the `sqlite+aiosqlite` prefix with standard `sqlite` to run synchronously.
