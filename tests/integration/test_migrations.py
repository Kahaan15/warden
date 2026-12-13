"""Alembic migration tests (§13.2, §23).

Warden creates tables with ``Base.metadata.create_all`` at startup, so the
migrations can rot without anything failing — right up until an operator runs
them. Two things were wrong: nothing checked that the migration chain produces
the schema the models describe, and ``env.py`` read the database URL from
``alembic.ini`` while the application read it from ``WARDEN_DB_PATH``, so a
non-default path migrated the wrong file silently.

The SQLite file is the only real state in the system (§23), which makes both of
those worth a test.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import typing

import pytest

from app.db.models import Base

EXPECTED_TABLES = {
    "incidents",
    "state_transitions",
    "hypotheses",
    "tool_calls",
    "approvals",
    "reports",
    "incident_memory",
}


def _run_alembic(db_path: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the Alembic CLI against a specific database path."""
    import os

    env = os.environ.copy()
    env["WARDEN_DB_PATH"] = db_path
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
        check=False,
    )


def _tables(db_path: str) -> set[str]:
    """Return the table names present in a SQLite database."""
    connection = sqlite3.connect(db_path)
    try:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    finally:
        connection.close()
    return {row[0] for row in rows}


@pytest.fixture
def migrated_db(tmp_path: typing.Any) -> str:
    """A database at head, created purely by the migration chain."""
    db_path = str(tmp_path / "migrated.db")
    result = _run_alembic(db_path, "upgrade", "head")
    assert result.returncode == 0, f"alembic upgrade failed:\n{result.stderr}"
    return db_path


def test_migrations_run_from_scratch(migrated_db: str) -> None:
    """`alembic upgrade head` builds the database from nothing."""
    assert _tables(migrated_db), "migrations produced no tables"


def test_migrations_target_the_configured_database(migrated_db: str) -> None:
    """Migrations honour WARDEN_DB_PATH rather than alembic.ini's default.

    Previously they always wrote to ``./data/warden.db``, so an operator who
    moved the database migrated the wrong file and saw no error.
    """
    assert "alembic_version" in _tables(migrated_db)


def test_migration_schema_matches_the_models(migrated_db: str) -> None:
    """Every table the ORM declares exists after migrating (§13.2)."""
    migrated = _tables(migrated_db)
    declared = set(Base.metadata.tables)

    missing = declared - migrated
    assert not missing, f"migrations do not create: {sorted(missing)}"


def test_all_seven_bible_tables_are_present(migrated_db: str) -> None:
    """The seven tables §13.2 specifies are all created."""
    assert _tables(migrated_db) >= EXPECTED_TABLES


def test_migrations_are_idempotent(migrated_db: str) -> None:
    """Re-running at head is a no-op rather than an error."""
    result = _run_alembic(migrated_db, "upgrade", "head")

    assert result.returncode == 0, result.stderr


def test_downgrade_to_base_is_reversible(migrated_db: str) -> None:
    """The chain can be walked back down, so a bad deploy is recoverable."""
    result = _run_alembic(migrated_db, "downgrade", "base")
    assert result.returncode == 0, f"downgrade failed:\n{result.stderr}"

    remaining = _tables(migrated_db)
    assert not (EXPECTED_TABLES & remaining), f"tables survived downgrade: {remaining}"
