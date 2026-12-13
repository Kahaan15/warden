"""The incident lifecycle as callers actually drive it, end to end through the API.

Each test here pins a defect found by reading and probing the running system:

- ``POST /incidents`` created an incident and never investigated it.
- The SSE stream never saw a state change made after it opened, so it never
  emitted ``complete``.
- A verifier failure after an approved fix rolled back the write tool's audit
  row and the token decision — erasing the record of an action that had already
  happened.
- A failed verification looped back to INVESTIGATING and then nothing drove the
  investigation; and the fix-attempt counter reset with every request.
- An investigation interrupted by shutdown was never resumed (§19.2).
"""

from __future__ import annotations

import asyncio
import json
import typing
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.planner.schemas import PlannerResponse
from app.agents.verifier.schemas import VerificationOutcome, VerifierResponse
from app.config import get_settings
from app.db import crud
from app.db.models import Approval, Incident, StateTransition, ToolCall
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.runner import InvestigationRunner
from app.orchestrator.state_machine import IncidentState, transition_incident
from app.security import approval

if typing.TYPE_CHECKING:
    from fastapi import FastAPI
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncEngine

TARGET = {"container_name": "target_backend-api"}

PROPOSE_FIX = PlannerResponse(
    action="propose_fix",
    proposed_fix={
        "tool_name": "restart_container",
        "params": TARGET,
        "blast_radius": "single container restart",
        "rationale": "backend is crash-looping",
        "expected_outcome": "backend health check returns 200",
        "hypothesis": {
            "summary": "backend container crashed",
            "confidence": 0.9,
            "supporting_evidence": [],
            "contradicting_evidence": [],
        },
    },
)

ESCALATE = PlannerResponse(action="escalate", escalation_reason="no further fix available")


def _verifier_returning(passed: bool) -> MagicMock:
    """A VerifierAgent stand-in that concludes immediately."""
    agent = MagicMock()
    agent.start_verification = AsyncMock(
        return_value=(
            VerifierResponse(
                action="complete",
                outcome=VerificationOutcome(
                    passed=passed,
                    evidence=["health check observed"],
                    explanation="recovered" if passed else "still failing",
                ),
            ),
            [],
        )
    )
    return agent


def _planner_returning(*responses: PlannerResponse) -> MagicMock:
    """A PlannerAgent stand-in whose initial plan is each response in turn."""
    agent = MagicMock()
    agent.create_initial_plan = AsyncMock(side_effect=[(r, []) for r in responses])
    return agent


@pytest.fixture
def auto_investigate(monkeypatch: pytest.MonkeyPatch) -> typing.Iterator[None]:
    """Turn background investigation on for this test."""
    monkeypatch.setenv("WARDEN_AUTO_INVESTIGATE", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _seed_awaiting_approval(engine: AsyncEngine, incident_id: str) -> str:
    """Create an incident awaiting approval of restart_container, and its token."""
    now = datetime.now(UTC).isoformat()
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add(
            Incident(
                id=incident_id,
                goal="backend is failing",
                state=IncidentState.AWAITING_APPROVAL.value,
                created_at=now,
                updated_at=now,
            )
        )
        await session.flush()
        token = await approval.issue_token(
            session, incident_id, "restart_container", TARGET, "backend health check returns 200"
        )
        await session.commit()
    return token


async def _incident_state(engine: AsyncEngine, incident_id: str) -> str:
    async with AsyncSession(engine) as session:
        incident = await crud.get_incident(session, incident_id)
        assert incident is not None
        return incident.state


# ── POST /incidents runs the investigation ───────────────────────────────────


async def test_post_incident_investigates_in_the_background(
    client: AsyncClient, test_app: FastAPI, test_engine: AsyncEngine, auto_investigate: None
) -> None:
    """Creating an incident returns at once, and the investigation then runs."""
    planner = _planner_returning(PROPOSE_FIX)

    with patch("app.orchestrator.orchestrator.PlannerAgent", return_value=planner):
        response = await client.post("/incidents/", json={"goal": "backend is failing"})
        assert response.status_code == 201
        assert response.json()["state"] == IncidentState.RECEIVED.value
        incident_id = response.json()["incident_id"]

        await test_app.state.runner.wait_idle(timeout=10)

    detail = (await client.get(f"/incidents/{incident_id}")).json()
    assert detail["state"] == IncidentState.AWAITING_APPROVAL.value
    assert detail["pending_approval"]["tool_name"] == "restart_container"
    planner.create_initial_plan.assert_awaited_once()


async def test_post_incident_does_not_investigate_when_disabled(
    client: AsyncClient, test_app: FastAPI
) -> None:
    """With auto-investigation off the incident is left for manual driving."""
    response = await client.post("/incidents/", json={"goal": "manual drive"})

    assert not test_app.state.runner.is_running(response.json()["incident_id"])


# ── SSE stream sees changes made after it opened ─────────────────────────────


async def test_stream_reports_a_state_change_made_after_it_opened(
    client: AsyncClient, test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stream must observe the background investigation's commits.

    A single long-lived session served the Incident row from its identity map,
    so the stream saw new transitions but never the new state, and ran until
    its 30-minute timeout instead of emitting ``complete``.
    """
    monkeypatch.setattr("app.api.stream.POLL_INTERVAL_SECONDS", 0.05)
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        incident = await crud.create_incident(session, "watch me")
        await session.commit()

    async def finish_later() -> None:
        await asyncio.sleep(0.3)
        async with AsyncSession(test_engine) as session:
            await transition_incident(session, incident.id, IncidentState.INVESTIGATING, "go")
            await transition_incident(session, incident.id, IncidentState.ESCALATED, "done")
            await session.commit()

    finisher = asyncio.create_task(finish_later())
    body = ""
    async with asyncio.timeout(10):
        async with client.stream("GET", f"/incidents/{incident.id}/stream") as response:
            async for chunk in response.aiter_text():
                body += chunk
                if "event: complete" in body:
                    break
    await finisher

    assert "event: snapshot" in body
    assert "event: complete" in body
    assert '"state": "ESCALATED"' in body


# ── The approved fix is durable, whatever verification does ──────────────────


async def test_verifier_crash_escalates_and_keeps_the_audit_record(
    client: AsyncClient, test_engine: AsyncEngine
) -> None:
    """An action that ran stays recorded even when verification blows up."""
    token = await _seed_awaiting_approval(test_engine, "inc_verifier_crash")
    crashing = MagicMock()
    crashing.start_verification = AsyncMock(side_effect=RuntimeError("model unreachable"))

    with (
        patch(
            "app.tools.docker_client.DockerClientWrapper.restart_container",
            new_callable=AsyncMock,
            return_value={"status": "restarted"},
        ) as restart,
        patch("app.orchestrator.orchestrator.VerifierAgent", return_value=crashing),
    ):
        response = await client.post(
            "/incidents/inc_verifier_crash/approve",
            json={"approval_token": token, "decision": "approve"},
        )

    assert response.status_code == 200, response.text
    assert response.json()["state"] == IncidentState.ESCALATED.value
    restart.assert_awaited_once()

    async with AsyncSession(test_engine) as session:
        calls = (
            (await session.execute(select(ToolCall).where(ToolCall.approval_token == token)))
            .scalars()
            .all()
        )
        record = (
            await session.execute(select(Approval).where(Approval.token == token))
        ).scalar_one()
    assert [c.tool_name for c in calls] == ["restart_container"]
    assert record.decision == "approved"


async def test_spent_token_cannot_re_run_the_fix_after_a_verifier_crash(
    client: AsyncClient, test_engine: AsyncEngine
) -> None:
    """Because the record survives, the token cannot be replayed."""
    token = await _seed_awaiting_approval(test_engine, "inc_no_replay")
    crashing = MagicMock()
    crashing.start_verification = AsyncMock(side_effect=RuntimeError("model unreachable"))

    with (
        patch(
            "app.tools.docker_client.DockerClientWrapper.restart_container",
            new_callable=AsyncMock,
            return_value={"status": "restarted"},
        ) as restart,
        patch("app.orchestrator.orchestrator.VerifierAgent", return_value=crashing),
    ):
        await client.post(
            "/incidents/inc_no_replay/approve",
            json={"approval_token": token, "decision": "approve"},
        )
        replay = await client.post(
            "/incidents/inc_no_replay/approve",
            json={"approval_token": token, "decision": "approve"},
        )

    assert replay.status_code == 409
    restart.assert_awaited_once()


# ── The loop-back edge is driven ─────────────────────────────────────────────


async def test_failed_verification_resumes_the_investigation_with_history(
    client: AsyncClient, test_app: FastAPI, test_engine: AsyncEngine, auto_investigate: None
) -> None:
    """VERIFYING → INVESTIGATING starts a new investigation that knows what failed."""
    token = await _seed_awaiting_approval(test_engine, "inc_loop_back")
    planner = _planner_returning(ESCALATE)

    with (
        patch(
            "app.tools.docker_client.DockerClientWrapper.restart_container",
            new_callable=AsyncMock,
            return_value={"status": "restarted"},
        ),
        patch(
            "app.orchestrator.orchestrator.VerifierAgent",
            return_value=_verifier_returning(passed=False),
        ),
        patch("app.orchestrator.orchestrator.PlannerAgent", return_value=planner),
    ):
        response = await client.post(
            "/incidents/inc_loop_back/approve",
            json={"approval_token": token, "decision": "approve"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["state"] == IncidentState.INVESTIGATING.value
        assert response.json()["investigation_resumed"] is True

        await test_app.state.runner.wait_idle(timeout=10)

    assert await _incident_state(test_engine, "inc_loop_back") == IncidentState.ESCALATED.value

    context = planner.create_initial_plan.await_args.kwargs["context"]
    attempts = context["previous_fix_attempts"]
    assert attempts[0]["tool_name"] == "restart_container"
    assert attempts[0]["params"] == TARGET
    assert "FAILED" in attempts[0]["verification"]


async def test_fix_attempt_limit_survives_new_orchestrators(test_engine: AsyncEngine) -> None:
    """The attempt counter comes from the state history, not from memory.

    Every API request builds a fresh Orchestrator, so an in-memory counter was
    always zero and "max fix attempts exceeded → ESCALATED" could never fire.
    """
    incident_id = "inc_attempts"
    now = datetime.now(UTC).isoformat()
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        session.add(
            Incident(
                id=incident_id,
                goal="g",
                state=IncidentState.VERIFYING.value,
                created_at=now,
                updated_at=now,
            )
        )
        await session.flush()
        for _ in range(2):  # two earlier fixes, each failed verification
            session.add(
                StateTransition(
                    incident_id=incident_id,
                    from_state=IncidentState.VERIFYING.value,
                    to_state=IncidentState.INVESTIGATING.value,
                    reason="Verification outcome: FAILED",
                    transitioned_at=now,
                )
            )
        await session.commit()

    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, MagicMock())
        await orchestrator.resume(incident_id)
        assert orchestrator.verification_attempts == 2

        with patch(
            "app.orchestrator.orchestrator.VerifierAgent",
            return_value=_verifier_returning(passed=False),
        ):
            await orchestrator.run_verification_loop()
        await session.commit()

    assert orchestrator.current_state == IncidentState.ESCALATED


# ── Restart survival (§19.2) ─────────────────────────────────────────────────


async def test_shutdown_leaves_incident_resumable_and_startup_resumes_it(
    test_engine: AsyncEngine,
) -> None:
    """Kill mid-investigation, restart, and the incident carries on."""
    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    async with factory() as session:
        incident = await crud.create_incident(session, "survive a restart", json.dumps({"k": 1}))
        await session.commit()

    never = asyncio.Event()

    async def hang(*_args: typing.Any, **_kwargs: typing.Any) -> typing.Any:
        await never.wait()

    stuck = MagicMock()
    stuck.create_initial_plan = AsyncMock(side_effect=hang)

    # First process: the investigation is under way when shutdown arrives.
    with patch("app.orchestrator.orchestrator.PlannerAgent", return_value=stuck):
        first = InvestigationRunner(factory, MagicMock())
        assert await first.resume_interrupted() == [incident.id]
        for _ in range(100):
            if await _incident_state(test_engine, incident.id) == "INVESTIGATING":
                break
            await asyncio.sleep(0.02)
        await first.shutdown(timeout=5)

    assert await _incident_state(test_engine, incident.id) == IncidentState.INVESTIGATING.value

    # Second process: start-up finds it and finishes the job.
    planner = _planner_returning(ESCALATE)
    with patch("app.orchestrator.orchestrator.PlannerAgent", return_value=planner):
        second = InvestigationRunner(factory, MagicMock())
        assert await second.resume_interrupted() == [incident.id]
        await second.wait_idle(timeout=10)

    assert await _incident_state(test_engine, incident.id) == IncidentState.ESCALATED.value
    assert planner.create_initial_plan.await_args.kwargs["context"] == {"k": 1}


async def test_runner_never_runs_two_investigations_of_one_incident(
    test_engine: AsyncEngine,
) -> None:
    """Starting an incident that is already running is a no-op."""
    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    async with factory() as session:
        incident = await crud.create_incident(session, "once only")
        await session.commit()

    gate = asyncio.Event()

    async def wait_then_escalate(*_args: typing.Any, **_kwargs: typing.Any) -> typing.Any:
        await gate.wait()
        return ESCALATE, []

    planner = MagicMock()
    planner.create_initial_plan = AsyncMock(side_effect=wait_then_escalate)

    with patch("app.orchestrator.orchestrator.PlannerAgent", return_value=planner):
        runner = InvestigationRunner(factory, MagicMock())
        assert runner.start(incident.id, "once only") is True
        assert runner.start(incident.id, "once only") is False
        gate.set()
        await runner.wait_idle(timeout=10)

    planner.create_initial_plan.assert_awaited_once()


# ── An exhausted Verifier must still reach a verdict ─────────────────────────


async def test_verifier_out_of_steps_is_forced_to_a_verdict(test_engine: AsyncEngine) -> None:
    """Running out of diagnostic steps is not evidence that the fix failed.

    In a live run the Verifier spent its three steps — the last on a guessed URL
    that refused the connection — and never concluded. "No verdict" was recorded
    as FAILED with empty evidence, discarding a fix that had actually worked.
    """
    token = await _seed_awaiting_approval(test_engine, "inc_forced_verdict")
    keep_looking = VerifierResponse(
        action="investigate",
        next_steps=[{"tool_name": "list_containers", "params": {}, "rationale": "check"}],
    )
    verdict = VerifierResponse(
        action="complete",
        outcome=VerificationOutcome(
            passed=True,
            evidence=["tc_list shows target_postgres running and healthy"],
            explanation="Postgres is healthy; the failed URL check was a bad request.",
        ),
    )
    verifier = MagicMock()
    verifier.start_verification = AsyncMock(return_value=(keep_looking, []))
    verifier.refine_verification = AsyncMock(return_value=(keep_looking, []))
    verifier.force_verdict = AsyncMock(return_value=(verdict, []))

    registry = MagicMock()
    async with AsyncSession(test_engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)
        await orchestrator.resume("inc_forced_verdict")
        with (
            patch.object(
                orchestrator.executor,
                "execute_step",
                AsyncMock(return_value=MagicMock(success=True, data={"tool_call_id": "tc_list"})),
            ),
            patch("app.orchestrator.orchestrator.VerifierAgent", return_value=verifier),
        ):
            await orchestrator.approve(token)
            orchestrator._current_state = IncidentState.VERIFYING
            await transition_incident(
                session, "inc_forced_verdict", IncidentState.VERIFYING, "fix ran"
            )
            passed, _evidence, explanation = await orchestrator.run_verification_loop()
        await session.commit()

    assert passed is True
    assert orchestrator.current_state == IncidentState.RESOLVED
    verifier.force_verdict.assert_awaited_once()
    assert "bad request" in explanation

    async with AsyncSession(test_engine) as session:
        history = await crud.get_state_history(session, "inc_forced_verdict")
    assert "Explanation: Postgres is healthy" in (history[-1].reason or "")


def test_agents_are_told_the_real_health_endpoints() -> None:
    """The check_dependency_health description carries the configured URLs."""
    from app.agents.planner.prompts import build_tool_descriptions_from_specs
    from app.tools.read.health import CheckDependencyHealthTool

    described = build_tool_descriptions_from_specs([CheckDependencyHealthTool.spec])

    for service, url in get_settings().health_endpoints.items():
        assert f"{service}: {url}" in described
    assert "do not guess" in described
