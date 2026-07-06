# ADR 007: Automated Skeptical Verifier Agent and Loop-Back Design

## Context

Warden requires that every fix is verified to ensure it actually resolved the target incident before transitioning to the `RESOLVED` state (§1.3.3, §8.3).
1. **Retroactive Goalpost Moving**: Verification criteria must be declared *before* the fix is executed to prevent the system from redefining success after the fact.
2. **Skeptical Verification**: The verifier must actively attempt to *disprove* that the system has recovered. It cannot simply trust a command's "exit code 0."
3. **Execution Safety**: The verifier must have access to diagnostic tools to check logs, stats, and endpoints, but must be strictly blocked from executing mutating write actions.
4. **Resilience & Infinite Loops**: A failing fix must loop back to the investigation state to allow the planner to form new hypotheses, but must be bounded by a safety limit to prevent infinite runaway LLM loops.

## Decision

We implemented a dedicated Verifier Agent pipeline:
1. **Verifier Agent (`VerifierAgent`)**: Built using PydanticAI. The verifier receives the original incident goal, the proposed fix (including the write tool and parameters), and the pre-approved `expected_outcome` text.
2. **Read-Only Tool Boundary**: During initialization, the Verifier Agent's tool registry is filtered to expose only read-only tools (`ToolKind.READ`). Any attempts to invoke write tools will fail at the schema/registry level.
3. **Automated Verification Loop**: The Orchestrator drives a diagnostic step loop. The verifier agent issues 1-3 verification steps (such as fetching logs or stats) to systematically check the expected outcome. It analyzes the outputs of these read tools to form a final verdict.
4. **Database-Backed Persistence**: Stored the `expected_outcome` in the `approvals` database table to survive crashes or orchestrator restarts.
5. **State Transition Loop-Back**: 
   - On success (`passed=True`), the orchestrator transitions the state machine to `RESOLVED`.
   - On failure (`passed=False`), the state transitions back to `INVESTIGATING` with the verifier's evidence fed back into the Planner's observation history.
6. **Max Loop-Back Guardrail**: Imposed a safety limit (`verification_attempts` capped at 2 retries per incident). Exceeding this limit immediately escalates the incident to `ESCALATED` to prevent infinite loops.

## Consequences

1. **Grounded Success Verification**: Incidents are only marked `RESOLVED` when skeptical read tools confirm recovery, preventing false positives.
2. **Type Safety & Sandbox Restrictions**: Complete safety at the tool layer, keeping the Verifier Agent sandboxed from mutating state.
3. **Runaway Prevention**: The loop-back retry cap ensures that Warden escalates to a human operator when multiple proposed fixes fail to resolve the underlying issue.
