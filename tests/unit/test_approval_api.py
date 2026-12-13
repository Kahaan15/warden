from unittest.mock import AsyncMock

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import crud
from app.db.models import Incident
from app.orchestrator.state_machine import IncidentState
from app.security import approval


async def test_approve_incident_success(client: AsyncClient, test_session: AsyncSession) -> None:
    """POST /incidents/{id}/approve with valid token executes the fix
    and transitions to VERIFYING.
    """
    # Seed an incident in AWAITING_APPROVAL state
    incident = Incident(
        id="inc_api_approve",
        goal="test api approve",
        context_json=None,
        state=IncidentState.AWAITING_APPROVAL.value,
        created_at="2026-07-03T10:15:00Z",
        updated_at="2026-07-03T10:15:00Z",
    )
    test_session.add(incident)
    await test_session.flush()

    # Create an approval record
    token = "apr_test_api_token"
    tool_name = "restart_container"
    params = {"container_name": "target_backend"}
    params_hash = approval.compute_params_hash(tool_name, params)

    # Store the parameters in the database
    import json

    await crud.create_approval(
        session=test_session,
        incident_id="inc_api_approve",
        tool_name=tool_name,
        params_hash=params_hash,
        params_json=json.dumps(params),
        token=token,
        expires_at="2099-07-03T10:15:00Z",  # far in the future
    )
    await test_session.commit()

    # Mock the tool run execution in the docker client wrapper inside the app state registry
    # Let's inspect client.app / request.app configuration
    # Note: client has base_url and app is mounted on client or request
    # Let's see how request.app.state.registry is mockable
    # We can patch DockerClientWrapper.restart_container
    from unittest.mock import patch

    with (
        patch(
            "app.tools.docker_client.DockerClientWrapper.restart_container", new_callable=AsyncMock
        ) as mock_restart,
        patch(
            "app.orchestrator.orchestrator.Orchestrator.run_verification_loop",
            new_callable=AsyncMock,
        ) as mock_verify,
    ):
        mock_restart.return_value = {"status": "restarted", "container_name": "target_backend"}
        mock_verify.return_value = (True, ["Verified successfully"], "Success")

        response = await client.post(
            f"/incidents/{incident.id}/approve",
            json={"approval_token": token, "decision": "approve"},
        )

        assert response.status_code == 200, f"Error response: {response.text}"
        data = response.json()
        assert data["incident_id"] == incident.id
        assert data["state"] == IncidentState.VERIFYING.value
        assert data["decision"] == "approved"
        assert data["tool_executed"] == "restart_container"
        assert data["execution_success"] is True
        assert data["verification_passed"] is True
        assert data["verification_evidence"] == ["Verified successfully"]

        mock_restart.assert_awaited_once_with("target_backend")


async def test_approve_incident_rejected(client: AsyncClient, test_session: AsyncSession) -> None:
    """POST /incidents/{id}/approve with reject decision transitions to CLOSED_NO_ACTION."""
    incident = Incident(
        id="inc_api_reject",
        goal="test api reject",
        context_json=None,
        state=IncidentState.AWAITING_APPROVAL.value,
        created_at="2026-07-03T10:15:00Z",
        updated_at="2026-07-03T10:15:00Z",
    )
    test_session.add(incident)
    await test_session.flush()

    token = "apr_test_reject_token"
    tool_name = "restart_container"
    params = {"container_name": "target_backend"}
    params_hash = approval.compute_params_hash(tool_name, params)

    import json

    await crud.create_approval(
        session=test_session,
        incident_id="inc_api_reject",
        tool_name=tool_name,
        params_hash=params_hash,
        params_json=json.dumps(params),
        token=token,
        expires_at="2099-07-03T10:15:00Z",
    )
    await test_session.commit()

    response = await client.post(
        f"/incidents/{incident.id}/approve",
        json={"approval_token": token, "decision": "reject"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["incident_id"] == incident.id
    assert data["state"] == IncidentState.CLOSED_NO_ACTION.value
    assert data["decision"] == "rejected"


async def test_approve_incident_wrong_state(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """POST /incidents/{id}/approve on non-AWAITING_APPROVAL returns 409 conflict."""
    incident = Incident(
        id="inc_api_conflict",
        goal="test api conflict",
        context_json=None,
        state=IncidentState.RECEIVED.value,
        created_at="2026-07-03T10:15:00Z",
        updated_at="2026-07-03T10:15:00Z",
    )
    test_session.add(incident)
    await test_session.commit()

    response = await client.post(
        f"/incidents/{incident.id}/approve",
        json={"approval_token": "some_token", "decision": "approve"},
    )

    assert response.status_code == 409
    assert "not AWAITING_APPROVAL" in response.json()["detail"]


async def test_approve_incident_invalid_token(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """POST /incidents/{id}/approve with wrong token returns 400."""
    incident = Incident(
        id="inc_api_invalid_token",
        goal="test api invalid token",
        context_json=None,
        state=IncidentState.AWAITING_APPROVAL.value,
        created_at="2026-07-03T10:15:00Z",
        updated_at="2026-07-03T10:15:00Z",
    )
    test_session.add(incident)
    await test_session.commit()

    response = await client.post(
        f"/incidents/{incident.id}/approve",
        json={"approval_token": "apr_nonexistent", "decision": "approve"},
    )

    assert response.status_code == 400
    assert "token does not match" in response.json()["detail"]
