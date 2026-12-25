"""Does Warden actually diagnose the fault? (§18.3, §19.1)

The existing failure-injection suite validates plumbing: injection, cleanup,
state transitions, persistence. It does not validate diagnosis — its mock
Planner's hypothesis is *set to* ``scenario.expected_root_cause``, and the test
then asserts that same string appears in the report. That is a constant compared
to itself.

§18.3 asked for something different: inject scenario N, invoke Warden with a
generic goal, and assert the final hypothesis's root cause matches the
scenario's ``expected_root_cause`` **by embedding similarity, not exact string
match**, because root-cause phrasing legitimately varies run to run.

That requires a live model — §19.1 is explicit that failure injection runs
against a real Ollama instance rather than fixtures, since the whole point is
testing real model reasoning against real injected failures. These tests skip
cleanly when no model or no Docker is available, so the suite stays runnable in
CI without pretending to have measured anything.

Run them deliberately::

    pytest tests/failure_injection/test_diagnosis_quality.py -m live_model -v
"""

from __future__ import annotations

import asyncio
import typing

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.config import get_settings
from app.db import crud
from app.memory.retrieval import cosine_similarity, embed_text
from app.orchestrator.orchestrator import Orchestrator
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry
from tests.failure_injection.scenarios import get_scenario, is_docker_available

if typing.TYPE_CHECKING:
    from app.orchestrator.state_machine import IncidentState

pytestmark = [pytest.mark.live_model, pytest.mark.uses_network]

# A correct diagnosis phrased differently should still clear this; an unrelated
# diagnosis should not. Calibrated against nomic-embed-text, where related
# incident descriptions score ~0.65 and unrelated ones ~0.43.
SIMILARITY_THRESHOLD = 0.55

# Investigations are slow on CPU; keep each scenario bounded.
MAX_STEPS = 6
SCENARIO_TIMEOUT_SECONDS = 2400


def _model_available() -> bool:
    """Return True if the configured model endpoint answers."""
    settings = get_settings()
    base = settings.llm_base_url.replace("/v1", "").rstrip("/")
    try:
        response = httpx.get(f"{base}/api/tags", timeout=5.0)
    except Exception:
        return False
    return response.status_code == 200


requires_live_stack = pytest.mark.skipif(
    not (is_docker_available() and _model_available()),
    reason="needs a running Docker daemon and a reachable model endpoint",
)


async def _run_scenario(
    scenario_name: str, test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> tuple[IncidentState, list[typing.Any], str]:
    """Inject a fault, investigate it for real, and return what Warden concluded.

    Args:
        scenario_name: Registered chaos scenario to inject.
        test_engine: Temporary database engine.
        monkeypatch: Used to bound the investigation length.

    Returns:
        A tuple of (final state, hypotheses, expected root cause).
    """
    monkeypatch.setenv("WARDEN_MAX_INVESTIGATION_STEPS", str(MAX_STEPS))
    get_settings.cache_clear()
    settings = get_settings()

    scenario = get_scenario(scenario_name)
    docker = DockerClientWrapper(settings.docker_base_url, settings.managed_container_prefix)

    # Inject inside the try: a half-applied injection must still be cleaned up.
    try:
        await scenario.inject()
        await docker.connect()
        registry = create_registry(docker)

        async with AsyncSession(test_engine, expire_on_commit=False) as session:
            orchestrator = Orchestrator(session, registry)
            state = await asyncio.wait_for(
                orchestrator.investigate(goal="something is wrong with my backend"),
                timeout=SCENARIO_TIMEOUT_SECONDS,
            )
            await session.commit()
            hypotheses = list(
                await crud.get_hypothesis_history(session, orchestrator.incident_id or "")
            )
    finally:
        await docker.close()
        await scenario.clean()
        get_settings.cache_clear()

    return state, hypotheses, scenario.expected_root_cause


async def _best_similarity(hypotheses: list[typing.Any], expected: str) -> tuple[float, str]:
    """Score the closest hypothesis against the expected root cause.

    Args:
        hypotheses: Every hypothesis recorded during the investigation.
        expected: The scenario's expected root cause.

    Returns:
        The best similarity score and the hypothesis text that achieved it.
    """
    settings = get_settings()
    expected_vector = await embed_text(expected, settings)

    best_score = 0.0
    best_text = ""
    for hypothesis in hypotheses:
        vector = await embed_text(hypothesis.summary, settings)
        score = cosine_similarity(expected_vector, vector)
        if score > best_score:
            best_score, best_text = score, hypothesis.summary
    return best_score, best_text


@requires_live_stack
@pytest.mark.anyio
@pytest.mark.parametrize(
    "scenario_name",
    ["dependency_outage", "oom_kill", "bad_deploy", "disk_pressure", "slow_death"],
)
async def test_warden_diagnoses_the_injected_fault(
    scenario_name: str, test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Warden's own hypothesis should match the fault that was actually injected.

    This is the assertion §18.3 asked for. It can legitimately fail: a scenario
    the model cannot diagnose is real information about the system, not a broken
    test. Failures here should be investigated, not silenced.
    """
    state, hypotheses, expected = await _run_scenario(scenario_name, test_engine, monkeypatch)

    assert hypotheses, f"{scenario_name}: investigation recorded no hypothesis at all"

    score, text = await _best_similarity(hypotheses, expected)

    # Shown for passing runs too (pytest -rP): similar wording is weak evidence,
    # so the winning hypothesis should be readable, not just its score.
    print(f"{scenario_name}: similarity {score:.3f}, final state {state}")
    print(f"  best : {text}")
    print(f"  last : {hypotheses[-1].summary}")

    assert score >= SIMILARITY_THRESHOLD, (
        f"{scenario_name}: Warden's best hypothesis did not match the injected fault.\n"
        f"  expected : {expected}\n"
        f"  best     : {text}\n"
        f"  similarity: {score:.3f} (threshold {SIMILARITY_THRESHOLD})\n"
        f"  final state: {state}"
    )


@requires_live_stack
@pytest.mark.anyio
async def test_investigation_gathers_real_evidence(
    test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real investigation makes real, successful read-tool calls.

    Guards against a regression where the agent produces confident prose without
    ever consulting the infrastructure (§1.3.4).
    """
    monkeypatch.setenv("WARDEN_MAX_INVESTIGATION_STEPS", str(MAX_STEPS))
    get_settings.cache_clear()
    settings = get_settings()

    scenario = get_scenario("dependency_outage")
    docker = DockerClientWrapper(settings.docker_base_url, settings.managed_container_prefix)

    try:
        await scenario.inject()
        await docker.connect()
        registry = create_registry(docker)

        async with AsyncSession(test_engine, expire_on_commit=False) as session:
            orchestrator = Orchestrator(session, registry)
            await asyncio.wait_for(
                orchestrator.investigate(goal="something is wrong with my backend"),
                timeout=SCENARIO_TIMEOUT_SECONDS,
            )
            await session.commit()
            tool_calls = list(
                await crud.get_tool_call_history(session, orchestrator.incident_id or "")
            )
    finally:
        await docker.close()
        await scenario.clean()
        get_settings.cache_clear()

    assert tool_calls, "the investigation made no tool calls"
    assert any(call.success for call in tool_calls), "no tool call succeeded"
    assert all(call.kind == "read" for call in tool_calls), (
        "an investigation must only use read tools (§1.3.2)"
    )
