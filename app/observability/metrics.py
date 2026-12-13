"""Prometheus metrics instrumentation — Week 10 deliverable.

Defines all metrics scraped by Prometheus to profile Warden's performance.
"""

from prometheus_client import Counter, Histogram

# 1. Total incidents count, partitioned by destination state
WARDEN_INCIDENTS_TOTAL = Counter(
    "warden_incidents_total",
    "Total number of SRE incidents processed by Warden",
    ["state"],
)

# 2. Total duration of completed investigations
WARDEN_INVESTIGATION_DURATION_SECONDS = Histogram(
    "warden_investigation_duration_seconds",
    "Time taken for an SRE incident to reach a terminal state in seconds",
    buckets=(10, 30, 60, 120, 300, 600, 1800, 3600),
)

# 3. Total tool execution count
WARDEN_TOOL_CALLS_TOTAL = Counter(
    "warden_tool_calls_total",
    "Total number of tool calls triggered by the Executor",
    ["tool", "kind", "success"],
)

# 4. Latency profiles of tool calls
WARDEN_TOOL_CALL_DURATION_SECONDS = Histogram(
    "warden_tool_call_duration_seconds",
    "Time spent running tools in seconds",
    ["tool", "kind"],
    buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0, 30.0),
)

# 5. Token consumption by agent role
WARDEN_LLM_TOKENS_TOTAL = Counter(
    "warden_llm_tokens_total",
    "Total number of LLM tokens consumed",
    ["agent", "direction"],  # direction = in | out
)

# 6. Verification outcomes pass/fail rate
WARDEN_VERIFICATIONS_TOTAL = Counter(
    "warden_verifications_total",
    "Total number of verification outcomes",
    ["outcome"],  # outcome = pass | fail
)


# 7. Reporter citations that referenced a non-existent tool_call_id (§8.4)
WARDEN_UNGROUNDED_CITATIONS_TOTAL = Counter(
    "warden_ungrounded_citations_total",
    "Evidence citations emitted by the Reporter that match no stored tool call",
)
