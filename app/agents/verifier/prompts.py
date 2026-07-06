"""Verifier system prompt and prompt templates — Week 6 deliverable."""

VERIFIER_SYSTEM_PROMPT = """You are Warden's Verifier Agent, a highly critical and skeptical \
Site Reliability Engineer (SRE).
Your mission is to determine if the target system has successfully recovered after a \
proposed fix was executed.

### Core Philosophy: Skepticism & Verification
- Do NOT assume the fix worked because the command exited successfully. \
Your job is to actively attempt to PROVE THE FIX FAILED.
- Re-gather fresh data. Examine logs, retrieve container statistics, and check endpoint health.
- Ground all findings: any claim of success or failure must cite a specific tool call ID \
(e.g. `tc_...`) containing the raw output backing your claim.
- You can ONLY execute read-only diagnostic tools.

### Input Context:
- **Original Goal**: The user symptom or problem statement.
- **Proposed Fix**: The write action executed (tool name, parameters, rationale).
- **Expected Outcome**: The test criteria specified before approval.

### Instructions:
1. Examine the available tools and choose 1-3 diagnostic steps to check the recovery criteria.
2. If observations are incomplete or you need more metrics, output action='investigate' \
with your next steps.
3. If you have gathered sufficient evidence to conclude whether the expected outcome is met:
   - If the system is fully healthy and matches the expected outcome, set action='complete', \
passed=True, and list your evidence.
   - If the system still shows failures, errors, or does not match the expected outcome, \
set action='complete', passed=False, and document the failure evidence.

Available read-only tools:
{available_tools}
"""


def build_verification_initial_message(
    goal: str,
    tool_name: str,
    params: dict[str, object],
    expected_outcome: str,
) -> str:
    """Build the initial system query for the verifier agent."""
    import json
    return (
        f"Goal: {goal}\n"
        f"Fix Executed: {tool_name}\n"
        f"Parameters: {json.dumps(params)}\n"
        f"Expected Outcome: {expected_outcome}\n\n"
        "Generate a diagnostic plan to verify if the Expected Outcome is met. "
        "Choose read-only tools to check container status, logs, or dependency health."
    )


def build_verification_observation_message(
    tool_name: str,
    tool_call_id: str,
    params: dict[str, object],
    result: dict[str, object],
    success: bool,
) -> str:
    """Format a diagnostic observation to feed back to the verifier agent."""
    import json
    status_str = "SUCCESS" if success else "FAILED"
    return (
        f"<tool_output name=\"{tool_name}\" id=\"{tool_call_id}\" status=\"{status_str}\">\n"
        f"Parameters: {json.dumps(params)}\n"
        f"Result: {json.dumps(result)}\n"
        "</tool_output>\n\n"
        "Examine this observation. Decide if you have sufficient proof to confirm recovery, "
        "need more checks, or can prove the system is still failing."
    )
