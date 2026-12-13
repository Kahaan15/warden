from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.models import Approval, Incident
from app.security import approval


@pytest.fixture
async def setup_incident(test_engine: AsyncEngine) -> str:
    """Setup a test incident in the database."""
    incident_id = "inc_test_approval"
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        incident = Incident(
            id=incident_id,
            goal="Test goal",
            context_json=None,
            state="AWAITING_APPROVAL",
            created_at=datetime.now(UTC).isoformat(),
            updated_at=datetime.now(UTC).isoformat(),
        )
        session.add(incident)
        await session.commit()
    return incident_id


async def test_issue_token_success(test_engine: AsyncEngine, setup_incident: str) -> None:
    """issue_token creates a cryptographically scoped, valid Approval record."""
    incident_id = setup_incident
    tool_name = "restart_container"
    params = {"container_name": "target_backend"}

    async with AsyncSession(test_engine) as session:
        token = await approval.issue_token(session, incident_id, tool_name, params)
        await session.commit()

    assert token.startswith("apr_")

    async with AsyncSession(test_engine) as session:
        record = await session.get(Approval, token)
        assert record is not None
        assert record.incident_id == incident_id
        assert record.tool_name == tool_name
        assert record.decision is None
        assert record.params_hash == approval.compute_params_hash(tool_name, params)


async def test_validate_and_consume_success(test_engine: AsyncEngine, setup_incident: str) -> None:
    """Valid token validates and transitions to approved exactly once."""
    incident_id = setup_incident
    tool_name = "restart_container"
    params = {"container_name": "target_backend"}

    async with AsyncSession(test_engine) as session:
        token = await approval.issue_token(session, incident_id, tool_name, params)
        await session.commit()

    async with AsyncSession(test_engine) as session:
        # First call succeeds
        valid = await approval.validate_and_consume_token(session, token, tool_name, params)
        await session.commit()
        assert valid is True

        # Second call fails (single-use constraint)
        valid_again = await approval.validate_and_consume_token(session, token, tool_name, params)
        await session.commit()
        assert valid_again is False

    async with AsyncSession(test_engine) as session:
        record = await session.get(Approval, token)
        assert record is not None
        assert record.decision == "approved"
        assert record.decided_at is not None


async def test_validate_fails_wrong_tool(test_engine: AsyncEngine, setup_incident: str) -> None:
    """Validation fails if wrong tool name is used (scope protection)."""
    incident_id = setup_incident
    tool_name = "restart_container"
    params = {"container_name": "target_backend"}

    async with AsyncSession(test_engine) as session:
        token = await approval.issue_token(session, incident_id, tool_name, params)
        await session.commit()

    async with AsyncSession(test_engine) as session:
        # Attempt validate on wrong tool
        valid = await approval.validate_and_consume_token(session, token, "docker_prune", params)
        await session.commit()
        assert valid is False

    async with AsyncSession(test_engine) as session:
        record = await session.get(Approval, token)
        assert record is not None
        assert record.decision == "invalid_scope"


async def test_validate_fails_wrong_params(test_engine: AsyncEngine, setup_incident: str) -> None:
    """Validation fails if parameters have been tampered with or do not match hash."""
    incident_id = setup_incident
    tool_name = "restart_container"
    params = {"container_name": "target_backend"}

    async with AsyncSession(test_engine) as session:
        token = await approval.issue_token(session, incident_id, tool_name, params)
        await session.commit()

    async with AsyncSession(test_engine) as session:
        # Attempt validate on different parameters
        different_params = {"container_name": "target_database"}
        valid = await approval.validate_and_consume_token(
            session, token, tool_name, different_params
        )
        await session.commit()
        assert valid is False

    async with AsyncSession(test_engine) as session:
        record = await session.get(Approval, token)
        assert record is not None
        assert record.decision == "invalid_scope"


async def test_validate_fails_expired(test_engine: AsyncEngine, setup_incident: str) -> None:
    """Validation fails if token validation is called after expiration TTL."""
    incident_id = setup_incident
    tool_name = "restart_container"
    params = {"container_name": "target_backend"}

    async with AsyncSession(test_engine) as session:
        token = await approval.issue_token(session, incident_id, tool_name, params)
        await session.commit()

    # Manually update the expires_at field in database to be in the past
    async with AsyncSession(test_engine) as session:
        db_approval = await session.get(Approval, token)
        assert db_approval is not None
        past_time = datetime.now(UTC) - timedelta(minutes=5)
        db_approval.expires_at = past_time.isoformat()
        await session.commit()

    async with AsyncSession(test_engine) as session:
        valid = await approval.validate_and_consume_token(session, token, tool_name, params)
        await session.commit()
        assert valid is False

    async with AsyncSession(test_engine) as session:
        record = await session.get(Approval, token)
        assert record is not None
        assert record.decision == "expired"


async def test_reject_token_success(test_engine: AsyncEngine, setup_incident: str) -> None:
    """reject_token successfully marks a token as rejected."""
    incident_id = setup_incident
    tool_name = "restart_container"
    params = {"container_name": "target_backend"}

    async with AsyncSession(test_engine) as session:
        token = await approval.issue_token(session, incident_id, tool_name, params)
        await session.commit()

    async with AsyncSession(test_engine) as session:
        await approval.reject_token(session, token)
        await session.commit()

    async with AsyncSession(test_engine) as session:
        record = await session.get(Approval, token)
        assert record is not None
        assert record.decision == "rejected"
        assert record.decided_at is not None
