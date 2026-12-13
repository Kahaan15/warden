# ADR 014: Structural Enforcement of the Safety Model

## Status
Accepted

## Context

Warden's thesis (§1.2) is that the LLM proposes and the system disposes. An
audit of the implementation against the Bible found that several of the
system's safety claims were documented and tested at the wrong layer, or not
enforced at all.

### The approval gate did not exist

§10.4 specifies a `requires_approval` decorator that refuses to execute a write
tool without a valid, parameter-scoped token. That decorator was never written.
`ToolSpec.requires_approval` was a field nothing read at execution time. Three
routes reached a write tool with no token whatsoever, all verified by probe:

| Route | Result |
|---|---|
| `registry.get("restart_container").run(params)` | executed |
| `Executor.execute_step(..., approval_token=None)` | executed, audit row written with `approval_token=NULL` |
| `Orchestrator.run_tool("restart_container", ...)` during `INVESTIGATING` | executed |

The third is the serious one: that is the exact path every Planner-emitted step
travels, and `ToolStep.tool_name` was an unconstrained `str`. A Planner that
named a write tool — through model error, or through a crafted log line, which
§17.2.4 explicitly anticipates — got an unapproved destructive action.

The token design itself was sound. Single-use and parameter-scoped replay were
both correctly implemented and verified working. The gate simply was not the
only road to execution.

### Declared limits were never enforced

`ToolSpec.timeout_seconds` and `ToolSpec.max_calls_per_incident` were both
declared and neither was read. §10.1 calls the latter "loop/runaway protection"
and §17.2 lists it as mitigation #5. A declared limit that is never enforced is
worse than no limit, because it reads as protection.

### Injection defence was inconsistent

§17.2.4 requires a boundary tag *and* a system-prompt rule declaring content
inside it to be data. Only the Verifier had both. The Planner — the agent that
reads `get_container_logs` output and whose next action names a tool — had the
tag without the rule. The Reporter had neither, while being fed raw
`result_json` from every tool call.

### One tool escaped the container allowlist entirely

`check_dependency_health` accepted an arbitrary URL with no allowlist. It is a
*read* tool, so it ran autonomously with no approval, on parameters chosen by
the Planner. The `target_` container-prefix allowlist that constrains every
other tool does not apply to it. That is a clean SSRF path into internal
services or a cloud metadata endpoint, with the response body returned into the
model's context as `body_snippet`.

### The deployment could not work, and said it was fine

The Compose stack mounted `/var/run/docker.sock` read-write while the image
correctly ran as non-root. Every Docker call failed with permission denied, and
`/readyz` returned `200 ok` because it only checked the database — the exact
call the README tells operators to verify their deployment with.

## Decision

1. **Two-layer approval gate.** `Executor.execute_step` calls
   `authorize_execution` before running any `WRITE` tool, which requires a token
   that exists, was approved, has not expired, is scoped to this exact tool and
   parameter hash, and has not already executed a tool call. Separately,
   `BaseTool.run` refuses to run a write tool unless a context variable marks the
   call authorized, which closes the direct-off-the-registry route regardless of
   entry point. Ten tests in `tests/unit/test_approval_gate.py` pin every route.

2. **The read/write boundary is a type.** `ToolStep.tool_name` and
   `VerificationStep.tool_name` accept only `ReadToolName`; `ProposedFix
   .tool_name` accepts only `WriteToolName` (see ADR-012). A Planner cannot name
   a write tool in an investigation step — the schema rejects the response before
   the Orchestrator ever sees it. This complements the gate rather than replacing
   it: the gate is what holds if the schema is ever loosened.

3. **Declared limits are enforced.** `BaseTool.run` wraps `run_impl` in
   `asyncio.wait_for(timeout=spec.timeout_seconds)` and reports a timeout as a
   timeout. `Executor.execute_step` counts prior calls for the incident and
   raises `ToolCallLimitExceededError` past `max_calls_per_incident`.

4. **All three agents declare tool output untrusted.** The Planner gained the
   missing rule; the Reporter gained an `<incident_trace>` boundary and an
   instruction to report on its contents rather than obey them.

5. **`check_dependency_health` is allowlisted.** Scheme must be http/https, host
   must appear in `WARDEN_ALLOWED_HEALTH_HOSTS`, and an allowlisted name that
   resolves into `169.254.0.0/16` is refused anyway, so a poisoned DNS answer
   cannot walk through the allowlist.

6. **A privilege-separated Docker proxy replaces the socket mount.** §14.2 names
   this as the production answer and calls socket access the single biggest
   deliberate risk in the system. The sidecar holds the socket and exposes only
   the endpoints the tool layer uses; `EXEC`, `SECRETS`, `VOLUMES`, `NETWORKS`
   and the rest are denied. Warden talks HTTP to the proxy and never mounts the
   socket, which fixes the permission failure and removes the risk rather than
   working around it.

7. **`/readyz` checks every critical dependency.** Docker is not optional —
   without it Warden cannot run a single tool — so an unreachable daemon is now
   `503 degraded`, naming which check failed.

8. **Production refuses the default credential.** `WardenSettings` raises if
   `WARDEN_ENV=production` and the API token is still the shipped placeholder.
   Development keeps the default so local runs stay frictionless.

9. **Constant-time token comparison.** `secrets.compare_digest` replaces `!=`.

## Consequences

- **The safety claims in the README are now true at the layer they claim.** The
  gate is structural, not a matter of calling the right method in the right
  order.
- **Defence in depth is real.** A successful prompt injection into the Planner
  now has to defeat a `Literal` type, then the Executor's token check, then the
  `BaseTool` context guard — none of which the model can influence.
- **Some legitimate direct calls now need ceremony.** Tests that exercise write
  tools must wrap them in `authorized_write(...)`. That is the intended cost:
  running a write tool is supposed to be deliberate.
- **The Compose deployment gains a service.** The proxy is one more container,
  in exchange for Warden no longer holding root-equivalent access to the host.
- **`/readyz` will now fail in environments where it previously passed.** That is
  the point — those environments were already broken, and silently.
