import json

import pytest

from app.config import Environment
from app.observability.logging import (
    bind_incident_context,
    clear_context,
    get_logger,
    setup_logging,
)


def test_json_output_in_production(capsys: pytest.CaptureFixture[str]) -> None:
    """In production mode, log output is valid JSON with expected keys."""
    # Configure logging for production
    setup_logging(Environment.PRODUCTION, "INFO")

    logger = get_logger("test_prod")
    logger.info("test_event", key="value")

    # Capture stderr
    captured = capsys.readouterr()
    output = captured.err.strip()

    # We find the log line that contains our event
    lines = [line for line in output.split("\n") if "test_event" in line]
    assert len(lines) == 1

    data = json.loads(lines[0])
    assert data["event"] == "test_event"
    assert data["key"] == "value"
    assert "timestamp" in data
    assert data["level"] == "info"


def test_incident_context_binding(capsys: pytest.CaptureFixture[str]) -> None:
    """After bind_incident_context(), log events include incident_id."""
    setup_logging(Environment.PRODUCTION, "INFO")

    bind_incident_context("inc_test_123")
    logger = get_logger("test_ctx")
    logger.info("ctx_event")
    clear_context()

    captured = capsys.readouterr()
    output = captured.err.strip()

    lines = [line for line in output.split("\n") if "ctx_event" in line]
    assert len(lines) == 1

    data = json.loads(lines[0])
    assert data["event"] == "ctx_event"
    assert data["incident_id"] == "inc_test_123"
