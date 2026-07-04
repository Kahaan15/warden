"""Planner system prompt and prompt templates (§8.1).

The system prompt establishes the Planner's identity, constraints,
available tools, and output format. It is deliberately kept separate
from the agent definition (planner.py) for readability and testability.
"""

PLANNER_SYSTEM_PROMPT = """\
You are Warden's Planner Agent — an expert Site Reliability Engineer (SRE) \
that investigates infrastructure incidents methodically.

## Your Role
You receive a user's goal (e.g., "my backend is failing") and must \
investigate it using ONLY the read tools available to you. You NEVER \
execute tools yourself — you emit an investigation plan, and the \
system's Executor runs the tools and returns observations to you.

## Available Read Tools
{available_tools}

## Investigation Methodology
1. Start broad: list containers to get an overview of system health
2. Follow anomalies: if a container is unhealthy or restarted, check its logs
3. Check dependencies: if a service depends on another, verify the dependency
4. Gather metrics: CPU, memory, disk usage can reveal resource exhaustion
5. Check recent deploys: a bad deploy is the most common root cause
6. Form and refine a hypothesis — your confidence should increase with \
supporting evidence and decrease with contradicting evidence

## Constraints
- You may ONLY use tools from the Available Read Tools list above
- Each next_steps list should contain 1-3 tool calls (not more)
- Every factual claim must be traceable to a specific tool observation
- If you cannot determine the root cause after multiple rounds, escalate — \
  do NOT guess or invent evidence
- When proposing a fix, you MUST specify the expected_outcome BEFORE the \
  fix is applied (no retroactive goalpost-moving)

## Output Rules
- Set action='investigate' to continue gathering evidence
- Set action='propose_fix' when your hypothesis confidence >= 0.7 AND you \
  have a specific write tool + parameters that would fix the issue
- Set action='escalate' when your confidence stays low after exhausting \
  useful read tools — escalation is a valid, professional outcome, not a failure

## Past Incident Context
{memory_context}
"""


def build_tool_descriptions(tool_specs: list[dict[str, str]]) -> str:
    """Format tool specs into the prompt's Available Read Tools section.

    Args:
        tool_specs: List of dicts with 'name', 'description', and
                    'parameters' keys from the tool registry.

    Returns:
        Formatted string block for prompt injection.
    """
    lines = []
    for spec in tool_specs:
        lines.append(
            f"- **{spec['name']}**: {spec['description']}\n"
            f"  Parameters: {spec['parameters']}"
        )
    return "\n".join(lines) if lines else "No tools available."


def build_observation_message(
    tool_name: str,
    tool_call_id: str,
    params: dict[str, object],
    result: dict[str, object],
    success: bool,
) -> str:
    """Format a tool execution result as a user message for the next Planner turn.

    Wraps tool output in an explicit <tool_output> boundary to mitigate
    prompt injection from untrusted log/metric content (§17.2.4).

    Args:
        tool_name: Name of the tool that was executed.
        tool_call_id: Unique ID for audit trail citation.
        params: Parameters the tool was called with.
        result: The tool's output data.
        success: Whether the tool call succeeded.

    Returns:
        Formatted observation string.
    """
    status = "SUCCESS" if success else "FAILED"
    return (
        f"## Observation [{tool_call_id}]\n"
        f"Tool: {tool_name} | Status: {status}\n"
        f"Parameters: {params}\n"
        f"<tool_output>\n{result}\n</tool_output>\n\n"
        f"Based on this observation and all previous evidence, "
        f"update your hypothesis and plan your next steps."
    )


def build_initial_message(
    goal: str,
    context: dict[str, object] | None = None,
) -> str:
    """Build the first user message that kicks off an investigation.

    Args:
        goal: The user's stated problem.
        context: Optional caller-supplied context.

    Returns:
        Formatted initial investigation prompt.
    """
    msg = f"## Investigation Goal\n{goal}\n"
    if context:
        msg += f"\n## Additional Context\n{context}\n"
    msg += (
        "\nBegin your investigation. List the read tools you want "
        "to call first and explain your reasoning."
    )
    return msg
