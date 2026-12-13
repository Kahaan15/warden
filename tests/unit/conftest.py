"""Unit-test fixtures that keep this layer offline.

Bible §19.1 defines unit tests as pure logic: no Docker, no LLM, fast enough to
run on every save. Four orchestrator test modules silently violated that — any
transition into a terminal state runs ``_generate_report_and_memory``, which
constructs a real ReporterAgent and calls a live model, and stores memory via a
real embedding request. Those files took minutes each and hung entirely when no
model was reachable.

The autouse fixture below stubs exactly those two escape hatches. Tests that
deliberately exercise agent internals (with PydanticAI's ``TestModel``, or by
asserting the Reporter's own fallback behaviour) opt out with
``@pytest.mark.uses_agents``.
"""

from __future__ import annotations

import typing

import pytest

from app.agents.reporter.schemas import ReporterResponse, ReporterSummary


@pytest.fixture(autouse=True)
def offline_agents(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the terminal reporting and embedding paths for unit tests.

    Args:
        request: Pytest request, used to honour the ``uses_agents`` marker.
        monkeypatch: Patching helper, scoped to the test.
    """
    if "uses_agents" in request.keywords:
        return

    async def _stub_report(
        _self: typing.Any,
        incident_id: str,
        goal: str,
        final_state: str,
        *args: typing.Any,
        **kwargs: typing.Any,
    ) -> ReporterResponse:
        return ReporterResponse(
            markdown="# Stubbed postmortem (unit test)",
            json_summary=ReporterSummary(
                incident_id=incident_id,
                goal=goal,
                final_state=final_state,
                root_cause="stubbed root cause",
                fix_applied="none",
                verification_passed=bool(kwargs.get("verification_passed")),
                evidence_citations=[],
                duration_ms=0,
            ),
        )

    async def _stub_embed(text: str, settings: typing.Any) -> list[float]:
        from app.memory.retrieval import generate_fallback_embedding

        return generate_fallback_embedding(text)

    monkeypatch.setattr("app.agents.reporter.reporter.ReporterAgent.generate_report", _stub_report)
    monkeypatch.setattr("app.memory.retrieval.embed_text", _stub_embed)


@pytest.fixture(autouse=True)
def no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail fast if a unit test attempts a real network call (§19.1).

    Unit tests reaching a live model is not a hypothetical: agent classes were
    once imported inside the functions that used them, so tests patched
    ``app.agents.*`` while the Orchestrator resolved its own module global.
    Moving those imports to module scope silently invalidated every patch, and
    the suite went from 18 seconds to over ten minutes while quietly calling
    Ollama. Nothing failed — it just got slow, which is the worst way for a test
    suite to break.

    This guard turns that failure mode into an immediate, named error. Tests
    that genuinely exercise HTTP (against a local stub) opt out with
    ``@pytest.mark.uses_network``.
    """
    if "uses_network" in request.keywords:
        return

    import httpx

    async def _blocked(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        raise RuntimeError(
            f"Unit tests must not make network calls (attempted: {request.method} "
            f"{request.url}). Mock the collaborator, or mark the test "
            f"@pytest.mark.uses_network."
        )

    # Patch the real-network transport only. ASGITransport, which the API tests
    # use to drive the app in-process, is a different class and stays allowed.
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _blocked, raising=True)


@pytest.fixture(autouse=True)
def reset_structlog() -> typing.Iterator[None]:
    """Restore structlog's default configuration around every unit test.

    ``setup_logging`` configures structlog with ``cache_logger_on_first_use``,
    which binds module-level loggers to whatever processor chain existed when
    they were first used. Once any test calls it, later tests cannot intercept
    log output with ``structlog.testing.capture_logs`` — and a log assertion
    that silently stops intercepting passes vacuously rather than failing.

    Resetting per test keeps log assertions order-independent.
    """
    import structlog

    structlog.reset_defaults()
    try:
        yield
    finally:
        structlog.reset_defaults()
