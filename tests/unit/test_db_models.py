import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.models import Incident, ToolCall


async def test_all_tables_created(test_engine: AsyncEngine) -> None:
    """All seven tables from §13.2 exist after migration."""
    expected_tables = {
        "incidents",
        "state_transitions",
        "hypotheses",
        "tool_calls",
        "approvals",
        "reports",
        "incident_memory",
    }
    async with AsyncSession(test_engine) as session:
        result = await session.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        tables = {row[0] for row in result.fetchall()}
        for table in expected_tables:
            assert table in tables


async def test_incident_roundtrip(test_engine: AsyncEngine) -> None:
    """Insert and read back an Incident row."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        incident = Incident(
            id="inc_test_123",
            goal="my backend is failing",
            context_json='{"service_hint": "backend-api"}',
            state="RECEIVED",
            created_at="2026-07-03T10:15:00Z",
            updated_at="2026-07-03T10:15:00Z",
            resolved_at=None,
        )
        session.add(incident)
        await session.commit()

    async with AsyncSession(test_engine) as session:
        db_incident = await session.get(Incident, "inc_test_123")
        assert db_incident is not None
        assert db_incident.id == "inc_test_123"
        assert db_incident.goal == "my backend is failing"
        assert db_incident.context_json == '{"service_hint": "backend-api"}'
        assert db_incident.state == "RECEIVED"
        assert db_incident.created_at == "2026-07-03T10:15:00Z"
        assert db_incident.updated_at == "2026-07-03T10:15:00Z"
        assert db_incident.resolved_at is None


async def test_tool_call_roundtrip(test_engine: AsyncEngine) -> None:
    """Insert and read back a ToolCall row."""
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        # Create parent incident first due to foreign key
        incident = Incident(
            id="inc_test_456",
            goal="test goal",
            context_json=None,
            state="INVESTIGATING",
            created_at="2026-07-03T10:15:00Z",
            updated_at="2026-07-03T10:15:00Z",
        )
        session.add(incident)

        tool_call = ToolCall(
            id="tool_call_1",
            incident_id="inc_test_456",
            tool_name="list_containers",
            kind="read",
            params_json="{}",
            result_json="[]",
            success=1,
            approval_token=None,
            started_at="2026-07-03T10:15:05Z",
            duration_ms=42,
        )
        session.add(tool_call)
        await session.commit()

    async with AsyncSession(test_engine) as session:
        db_tool_call = await session.get(ToolCall, "tool_call_1")
        assert db_tool_call is not None
        assert db_tool_call.id == "tool_call_1"
        assert db_tool_call.incident_id == "inc_test_456"
        assert db_tool_call.tool_name == "list_containers"
        assert db_tool_call.kind == "read"
        assert db_tool_call.params_json == "{}"
        assert db_tool_call.result_json == "[]"
        assert db_tool_call.success == 1
        assert db_tool_call.started_at == "2026-07-03T10:15:05Z"
        assert db_tool_call.duration_ms == 42


async def test_foreign_key_enforcement(test_engine: AsyncEngine) -> None:
    """Inserting a ToolCall with a nonexistent incident_id raises IntegrityError."""
    async with AsyncSession(test_engine) as session:
        tool_call = ToolCall(
            id="tool_call_invalid",
            incident_id="nonexistent_inc",
            tool_name="list_containers",
            kind="read",
            params_json="{}",
            result_json="[]",
            success=1,
            approval_token=None,
            started_at="2026-07-03T10:15:05Z",
            duration_ms=42,
        )
        session.add(tool_call)
        with pytest.raises(IntegrityError):
            await session.commit()
