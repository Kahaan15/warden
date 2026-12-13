"""Alembic environment configuration.

Runs migrations synchronously (standard ``alembic upgrade head`` CLI).
Imports ``Base.metadata`` from ``app.db.models`` for autogenerate support.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.db.models import Base

# Alembic Config object — provides access to alembic.ini values
config = context.config

# Set up Python logging from alembic.ini
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# MetaData for autogenerate support
target_metadata = Base.metadata


def resolve_database_url() -> str:
    """Return the database URL migrations should target.

    Warden's runtime honours ``WARDEN_DB_PATH``; alembic.ini hardcodes
    ``./data/warden.db``. Left alone, an operator who moves the database would
    migrate the wrong file and see no error — the SQLite file is the only real
    state in the system (§23), so that matters.

    Application settings win; alembic.ini remains the fallback so the CLI still
    works without the app importable.

    Returns:
        A synchronous SQLAlchemy URL for the configured database.
    """
    configured = config.get_main_option("sqlalchemy.url") or ""
    try:
        from app.config import get_settings

        db_path = get_settings().db_path
    except Exception:
        return configured
    return f"sqlite:///{db_path}"


# Point every migration at the same database the application uses.
config.set_main_option("sqlalchemy.url", resolve_database_url())


def ensure_db_dir() -> None:
    """Ensure the database directory exists if using SQLite."""
    url = config.get_main_option("sqlalchemy.url")
    if url and "sqlite" in url:
        from pathlib import Path

        db_path_str = url.split(":///")[1] if ":///" in url else None
        if db_path_str:
            Path(db_path_str).parent.mkdir(parents=True, exist_ok=True)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode — generates SQL without connecting."""
    ensure_db_dir()
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode — connects to the database."""
    ensure_db_dir()
    # Use synchronous engine for migrations (not async)
    # This is a deliberate choice: Alembic's async support is awkward,
    # and migrations are a CLI operation, not a hot path.
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        # Override async URL to sync for Alembic
        url=config.get_main_option("sqlalchemy.url", "").replace("sqlite+aiosqlite", "sqlite"),
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
