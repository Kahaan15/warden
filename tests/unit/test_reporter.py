"""Unit tests for the SRE postmortem Reporter Agent (§8.4, Week 7)."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.reporter.reporter import ReporterAgent
from app.db.models import Hypothesis, StateTransition, ToolCall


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
