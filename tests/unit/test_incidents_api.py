from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import crud


async def test_post_incidents_creates_investigation(client: AsyncClient) -> None:
    """POST /incidents returns 201 and creates a new incident in RECEIVED state."""
    response = await client.post(
        "/incidents/",
        json={"goal": "verify api creation", "context": {"hint": "backend"}},
    )

    assert response.status_code == 201
    data = response.json()
    assert "incident_id" in data
    assert data["state"] == "RECEIVED"
    assert data["goal"] == "verify api creation"
    assert data["resolved_at"] is None


async def test_get_incident_by_id(client: AsyncClient, test_session: AsyncSession) -> None:
    """GET /incidents/{id} returns full incident details, history, and tool calls."""
    # Seed an incident with crud
    incident = await crud.create_incident(test_session, "api detail test")
    await test_session.commit()

    response = await client.get(f"/incidents/{incident.id}")
    assert response.status_code == 200
    data = response.json()

    assert data["incident_id"] == incident.id
    assert data["goal"] == "api detail test"
    assert data["state"] == "RECEIVED"
    assert len(data["state_history"]) == 1
    assert data["state_history"][0]["to_state"] == "RECEIVED"
    assert data["state_history"][0]["reason"] == "Incident created"
    assert data["tool_calls"] == []


async def test_get_incident_not_found(client: AsyncClient) -> None:
    """GET /incidents/{fake_id} returns 404."""
    response = await client.get("/incidents/inc_fake12")
    assert response.status_code == 404
    assert response.json()["detail"] == "Incident 'inc_fake12' not found."


async def test_list_incidents_empty(client: AsyncClient) -> None:
    """GET /incidents returns an empty list when no incidents exist."""
    response = await client.get("/incidents/")
    assert response.status_code == 200
    assert response.json() == []


async def test_list_incidents_with_state_filter(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """GET /incidents lists incidents and applies filtering correctly."""
    # Seed two incidents
    inc1 = await crud.create_incident(test_session, "incident one")
    inc2 = await crud.create_incident(test_session, "incident two")

    # Manually change state of inc2 directly in DB
    inc2.state = "INVESTIGATING"
    await test_session.commit()

    # List all
    response = await client.get("/incidents/")
    assert response.status_code == 200
    all_data = response.json()
    assert len(all_data) == 2

    # Filter by RECEIVED
    response_received = await client.get("/incidents/?state=RECEIVED")
    assert response_received.status_code == 200
    received_data = response_received.json()
    assert len(received_data) == 1
    assert received_data[0]["incident_id"] == inc1.id

    # Filter by INVESTIGATING
    response_inv = await client.get("/incidents/?state=INVESTIGATING")
    assert response_inv.status_code == 200
    inv_data = response_inv.json()
    assert len(inv_data) == 1
    assert inv_data[0]["incident_id"] == inc2.id


async def test_get_incident_report_success(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """GET /incidents/{id}/report returns the persisted postmortem report."""
    incident = await crud.create_incident(test_session, "incident for report test")
    await test_session.commit()

    import json
    await crud.create_report(
        session=test_session,
        incident_id=incident.id,
        markdown="# Test SRE Postmortem",
        json_summary=json.dumps({"root_cause": "OOM memory crash test"}),
    )
    await test_session.commit()

    response = await client.get(f"/incidents/{incident.id}/report")
    assert response.status_code == 200
    data = response.json()
    assert data["incident_id"] == incident.id
    assert data["markdown"] == "# Test SRE Postmortem"
    assert data["json_summary"] == {"root_cause": "OOM memory crash test"}
    assert "generated_at" in data


async def test_get_incident_report_not_found(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """GET /incidents/{id}/report returns 404 if no report exists yet."""
    incident = await crud.create_incident(test_session, "incident without report test")
    await test_session.commit()

    response = await client.get(f"/incidents/{incident.id}/report")
    assert response.status_code == 404
    assert "has not been generated yet" in response.json()["detail"]
