"""Unit tests for the SRE postmortem Reporter Agent (§8.4, Week 7)."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.reporter.reporter import ReporterAgent, ground_citations
from app.agents.reporter.schemas import ReporterResponse, ReporterSummary
from app.db.models import Hypothesis, StateTransition, ToolCall
from app.observability.metrics import WARDEN_UNGROUNDED_CITATIONS_TOTAL

# Drives agent internals directly (TestModel / real fallback paths).
pytestmark = pytest.mark.uses_agents


@pytest.mark.anyio
async def test_reporter_agent_fallback_report() -> None:
    """generate_report returns a formatted fallback report when the LLM client fails."""
    agent = ReporterAgent(model="ollama:qwen2.5:7b")

    now = datetime.now(UTC).isoformat()
    transitions = [
        StateTransition(
            incident_id="inc_rep_fallback",
            from_state=None,
            to_state="RECEIVED",
            reason="Created",
            transitioned_at=now,
        ),
        StateTransition(
            incident_id="inc_rep_fallback",
            from_state="RECEIVED",
            to_state="INVESTIGATING",
            reason="Started",
            transitioned_at=now,
        ),
    ]
    tool_calls = [
        ToolCall(
            id="tc_1",
            incident_id="inc_rep_fallback",
            tool_name="list_containers",
            kind="read",
            params_json="{}",
            result_json='{"status": "ok"}',
            success=1,
            started_at=now,
            duration_ms=45,
        ),
        ToolCall(
            id="tc_2",
            incident_id="inc_rep_fallback",
            tool_name="restart_container",
            kind="write",
            params_json='{"container_name": "target_backend"}',
            result_json='{"status": "restarted"}',
            success=1,
            started_at=now,
            duration_ms=120,
        ),
    ]
    hypotheses = [
        Hypothesis(
            incident_id="inc_rep_fallback",
            summary="Backend OOM crash",
            confidence=0.85,
            supporting_evidence_json='["tc_1"]',
            created_at=now,
        )
    ]

    with patch("pydantic_ai.Agent.run", new_callable=AsyncMock) as mock_run:
        # Simulate LLM failure to trigger fallback code path
        mock_run.side_effect = Exception("Model not loaded")

        report = await agent.generate_report(
            incident_id="inc_rep_fallback",
            goal="Fix OOM issue",
            final_state="RESOLVED",
            transitions=transitions,
            tool_calls=tool_calls,
            hypotheses=hypotheses,
            duration_ms=5000,
            verification_passed=True,
            verification_evidence=["200 OK responded"],
        )

        assert report.markdown is not None
        assert "# SRE Incident Postmortem — inc_rep_fallback" in report.markdown
        assert "Backend OOM crash" in report.markdown

        summary = report.json_summary
        assert summary.incident_id == "inc_rep_fallback"
        assert summary.goal == "Fix OOM issue"
        assert summary.final_state == "RESOLVED"
        assert summary.fix_applied == "restart_container"
        assert summary.verification_passed is True
        assert "tc_1" in summary.evidence_citations
        assert "tc_2" in summary.evidence_citations


def _response(markdown: str, citations: list[str]) -> ReporterResponse:
    """Build a ReporterResponse carrying the given markdown and citation list."""
    return ReporterResponse(
        markdown=markdown,
        json_summary=ReporterSummary(
            incident_id="inc_ground",
            goal="backend failing",
            final_state="RESOLVED",
            root_cause="dependency outage",
            fix_applied="restart_container",
            verification_passed=True,
            evidence_citations=citations,
            duration_ms=1000,
        ),
    )


def test_ground_citations_strips_invented_ids() -> None:
    """Citations with no matching tool call are removed from the summary (§8.4)."""
    out = _response("Root cause confirmed [tc_aaaaaa].", ["tc_aaaaaa", "tc_ffffff"])

    grounded = ground_citations(out, valid_ids={"tc_aaaaaa"}, incident_id="inc_ground")

    assert grounded.json_summary.evidence_citations == ["tc_aaaaaa"]


def test_ground_citations_keeps_all_valid_ids() -> None:
    """A fully grounded report passes through unchanged."""
    out = _response("Evidence [tc_aaaaaa] and [tc_bbbbbb].", ["tc_aaaaaa", "tc_bbbbbb"])

    grounded = ground_citations(out, valid_ids={"tc_aaaaaa", "tc_bbbbbb"}, incident_id="inc_ground")

    assert grounded.json_summary.evidence_citations == ["tc_aaaaaa", "tc_bbbbbb"]


def test_ground_citations_counts_inline_hallucinations() -> None:
    """Inline markdown citations that match no tool call increment the metric."""
    before = WARDEN_UNGROUNDED_CITATIONS_TOTAL._value.get()
    out = _response("Claimed from [tc_dddddd], which never ran.", [])

    ground_citations(out, valid_ids={"tc_aaaaaa"}, incident_id="inc_ground")

    assert WARDEN_UNGROUNDED_CITATIONS_TOTAL._value.get() == before + 1


def test_ground_citations_empty_is_noop() -> None:
    """No citations and no inline references leaves the summary empty, not erroring."""
    out = _response("No specific evidence was gathered.", [])

    grounded = ground_citations(out, valid_ids=set(), incident_id="inc_ground")

    assert grounded.json_summary.evidence_citations == []
