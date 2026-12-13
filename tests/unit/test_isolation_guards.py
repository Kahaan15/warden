"""Meta-tests: prove the unit layer's isolation guards actually fire.

A guard nobody verifies is a guard that quietly stops working. These assert
that the fixtures in ``tests/unit/conftest.py`` really do block a live model
call and a real HTTP request (§19.1).
"""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.anyio
async def test_real_network_is_blocked() -> None:
    """An outbound HTTP request from a unit test raises, rather than hanging."""
    async with httpx.AsyncClient(timeout=1.0) as client:
        with pytest.raises(RuntimeError, match="must not make network calls"):
            await client.get("http://localhost:11434/v1/models")


@pytest.mark.anyio
async def test_reporter_generate_report_is_stubbed() -> None:
    """Terminal reporting is stubbed, so it cannot reach a live model."""
    from app.agents.reporter.reporter import ReporterAgent

    agent = ReporterAgent.__new__(ReporterAgent)  # no constructor, no model build
    result = await agent.generate_report(
        incident_id="inc_stub",
        goal="check the stub",
        final_state="RESOLVED",
        transitions=[],
        tool_calls=[],
        hypotheses=[],
        duration_ms=0,
    )

    assert result.json_summary.incident_id == "inc_stub"
    assert result.json_summary.root_cause == "stubbed root cause"


@pytest.mark.anyio
async def test_embedding_is_offline_and_deterministic() -> None:
    """Memory embedding falls back to the local deterministic vector."""
    from app.config import WardenSettings
    from app.memory.retrieval import embed_text, generate_fallback_embedding

    vector = await embed_text("backend is failing", WardenSettings())

    assert vector == generate_fallback_embedding("backend is failing")
    assert len(vector) == 128
