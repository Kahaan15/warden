from prometheus_client import REGISTRY

from app.observability.metrics import (
    WARDEN_INCIDENTS_TOTAL,
    WARDEN_LLM_TOKENS_TOTAL,
    WARDEN_TOOL_CALL_DURATION_SECONDS,
    WARDEN_TOOL_CALLS_TOTAL,
    WARDEN_VERIFICATIONS_TOTAL,
)


def test_incidents_metric() -> None:
    initial = REGISTRY.get_sample_value("warden_incidents_total", {"state": "RECEIVED"}) or 0.0
    WARDEN_INCIDENTS_TOTAL.labels(state="RECEIVED").inc()
    after = REGISTRY.get_sample_value("warden_incidents_total", {"state": "RECEIVED"})
    assert after == initial + 1.0


def test_tool_calls_metric() -> None:
    initial = (
        REGISTRY.get_sample_value(
            "warden_tool_calls_total",
            {"tool": "list_containers", "kind": "read", "success": "true"},
        )
        or 0.0
    )
    WARDEN_TOOL_CALLS_TOTAL.labels(tool="list_containers", kind="read", success="true").inc()
    after = REGISTRY.get_sample_value(
        "warden_tool_calls_total", {"tool": "list_containers", "kind": "read", "success": "true"}
    )
    assert after == initial + 1.0


def test_tool_call_duration_metric() -> None:
    initial_count = (
        REGISTRY.get_sample_value(
            "warden_tool_call_duration_seconds_count", {"tool": "list_containers", "kind": "read"}
        )
        or 0.0
    )
    WARDEN_TOOL_CALL_DURATION_SECONDS.labels(tool="list_containers", kind="read").observe(0.42)
    after_count = REGISTRY.get_sample_value(
        "warden_tool_call_duration_seconds_count", {"tool": "list_containers", "kind": "read"}
    )
    assert after_count == initial_count + 1.0


def test_llm_tokens_metric() -> None:
    initial = (
        REGISTRY.get_sample_value(
            "warden_llm_tokens_total", {"agent": "planner", "direction": "in"}
        )
        or 0.0
    )
    WARDEN_LLM_TOKENS_TOTAL.labels(agent="planner", direction="in").inc(100)
    after = REGISTRY.get_sample_value(
        "warden_llm_tokens_total", {"agent": "planner", "direction": "in"}
    )
    assert after == initial + 100.0


def test_verifications_metric() -> None:
    initial = REGISTRY.get_sample_value("warden_verifications_total", {"outcome": "pass"}) or 0.0
    WARDEN_VERIFICATIONS_TOTAL.labels(outcome="pass").inc()
    after = REGISTRY.get_sample_value("warden_verifications_total", {"outcome": "pass"})
    assert after == initial + 1.0
