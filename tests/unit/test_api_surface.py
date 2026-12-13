"""Tests for the API surface §7.1 specified but that was never built.

The audit found four gaps against §7.1/§7.4: no ``GET /tools`` registry
introspection, no ``GET /incidents/{id}/stream`` (which the demo script in §29
depends on to show tool calls streaming live), no ``Idempotency-Key`` handling
on mutating endpoints despite the Bible's note that agent clients retry, and no
single RFC 7807 error shape.
"""

from __future__ import annotations

import contextlib
import typing

import pytest

from app.api.idempotency import reset as reset_idempotency

if typing.TYPE_CHECKING:
    from httpx import AsyncClient

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture(autouse=True)
def clean_idempotency_store() -> typing.Iterator[None]:
    """Keep the in-process idempotency store from leaking between tests."""
    reset_idempotency()
    yield
    reset_idempotency()


# ── GET /tools ────────────────────────────────────────────────────────────────


async def test_tools_endpoint_lists_the_whole_allowlist(client: AsyncClient) -> None:
    """Every registered tool is described, split by kind."""
    response = await client.get("/tools")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == len(body["read_tools"]) + len(body["write_tools"])
    assert body["total"] == 10

    names = {tool["name"] for tool in body["read_tools"] + body["write_tools"]}
    assert "list_containers" in names
    assert "restart_container" in names


async def test_tools_endpoint_marks_write_tools_as_approval_gated(
    client: AsyncClient,
) -> None:
    """The safety classification is visible to any client (§1.3.2)."""
    body = (await client.get("/tools")).json()

    assert all(tool["requires_approval"] is False for tool in body["read_tools"])
    assert all(tool["requires_approval"] is True for tool in body["write_tools"])


async def test_tools_endpoint_exposes_input_schemas(client: AsyncClient) -> None:
    """Each tool publishes the schema its parameters are validated against."""
    body = (await client.get("/tools")).json()

    restart = next(t for t in body["write_tools"] if t["name"] == "restart_container")

    assert "container_name" in restart["input_schema"]["properties"]
    assert restart["timeout_seconds"] > 0
    assert restart["max_calls_per_incident"] > 0


# ── RFC 7807 problem details ──────────────────────────────────────────────────


async def test_not_found_uses_problem_details(client: AsyncClient) -> None:
    """A 404 returns the documented problem shape, not an ad hoc body."""
    response = await client.get("/incidents/inc_does_not_exist")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == 404
    assert body["title"] == "Not Found"
    assert "not found" in body["detail"].lower()
    assert body["instance"] == "/incidents/inc_does_not_exist"


async def test_validation_error_uses_problem_details(client: AsyncClient) -> None:
    """A malformed body returns 422 in the same shape, with field detail."""
    response = await client.post("/incidents/", json={}, headers=AUTH)

    assert response.status_code == 422
    body = response.json()
    assert body["title"] == "Validation Error"
    assert body["errors"], "field-level errors should be reported"


# ── Idempotency-Key ───────────────────────────────────────────────────────────


async def test_repeated_key_does_not_create_a_second_incident(
    client: AsyncClient,
) -> None:
    """A retried create returns the original incident (§7.4)."""
    payload = {"goal": "backend is failing"}
    headers = {**AUTH, "Idempotency-Key": "retry-key-1"}

    first = await client.post("/incidents/", json=payload, headers=headers)
    second = await client.post("/incidents/", json=payload, headers=headers)

    assert first.status_code == 201
    assert second.json()["incident_id"] == first.json()["incident_id"]

    listing = await client.get("/incidents/")
    assert len(listing.json()) == 1


async def test_different_keys_create_different_incidents(client: AsyncClient) -> None:
    """Distinct keys are distinct requests."""
    payload = {"goal": "backend is failing"}

    first = await client.post(
        "/incidents/", json=payload, headers={**AUTH, "Idempotency-Key": "key-a"}
    )
    second = await client.post(
        "/incidents/", json=payload, headers={**AUTH, "Idempotency-Key": "key-b"}
    )

    assert first.json()["incident_id"] != second.json()["incident_id"]


async def test_no_key_behaves_as_before(client: AsyncClient) -> None:
    """Omitting the header keeps the original non-idempotent behaviour."""
    payload = {"goal": "backend is failing"}

    first = await client.post("/incidents/", json=payload, headers=AUTH)
    second = await client.post("/incidents/", json=payload, headers=AUTH)

    assert first.json()["incident_id"] != second.json()["incident_id"]


async def test_empty_key_is_rejected(client: AsyncClient) -> None:
    """A blank key is a client error rather than a silent no-op."""
    response = await client.post(
        "/incidents/", json={"goal": "x"}, headers={**AUTH, "Idempotency-Key": "   "}
    )

    assert response.status_code == 400


async def test_overlong_key_is_rejected(client: AsyncClient) -> None:
    """Keys are bounded, so the store cannot be filled with junk."""
    response = await client.post(
        "/incidents/", json={"goal": "x"}, headers={**AUTH, "Idempotency-Key": "k" * 300}
    )

    assert response.status_code == 400


# ── SSE stream ────────────────────────────────────────────────────────────────


async def test_stream_404s_for_unknown_incident(client: AsyncClient) -> None:
    """Streaming a nonexistent incident is a clean 404."""
    response = await client.get("/incidents/inc_nope/stream")

    assert response.status_code == 404


async def test_stream_emits_snapshot_and_completes_for_terminal_incident(
    client: AsyncClient,
) -> None:
    """A terminal incident streams its history and closes immediately."""
    created = await client.post("/incidents/", json={"goal": "stream test"}, headers=AUTH)
    incident_id = created.json()["incident_id"]

    # Drive it to a terminal state so the stream terminates deterministically.
    from app.db.session import get_session
    from app.orchestrator.state_machine import IncidentState, transition_incident

    agen = get_session()
    session = await agen.__anext__()
    try:
        await transition_incident(session, incident_id, IncidentState.INVESTIGATING, "test")
        await transition_incident(session, incident_id, IncidentState.ESCALATED, "test")
        await session.commit()
    finally:
        # Drive the generator to completion so the session is released before
        # the loop closes; leaking it surfaces as an aiosqlite thread exception.
        with contextlib.suppress(StopAsyncIteration):
            await agen.__anext__()

    async with client.stream("GET", f"/incidents/{incident_id}/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = ""
        async for chunk in response.aiter_text():
            body += chunk
            if "event: complete" in body:
                break

    assert "event: snapshot" in body
    assert "event: state_transition" in body
    assert "ESCALATED" in body
