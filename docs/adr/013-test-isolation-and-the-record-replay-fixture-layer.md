# ADR 013: Test Isolation and the Record/Replay Fixture Layer

## Status
Accepted

## Context

Two problems, discovered together.

### 1. A hand-written rule engine was standing in for the model

`app/mcp/server.py` carried 231 lines gated behind `WARDEN_MOCK_AGENT=true` that
monkey-patched `pydantic_ai.Agent.run` with a decision tree:

```
postgres not running        -> "Database dependency outage on Postgres service container"
backend exit code 137       -> "Out of memory (OOM) termination on backend container"
backend exit code != 0      -> "Application startup failure due to syntax error..."
/large_disk_leak.img exists -> "High disk space pressure on container storage volume partition"
health == unhealthy         -> "Latency spike / gradual slow death degradation..."
```

Those five strings were character-for-character identical to the five
`expected_root_cause` values in `tests/failure_injection/scenarios.py`. Any E2E
run under that flag was scored against an answer key compiled into the
application.

Three separate problems: it lived in `app/` rather than `tests/`, so it shipped;
it called `container.exec(cmd=["ls", ...])` directly against the Docker client,
bypassing the tool registry and violating §1.3.1's "no arbitrary shell, ever";
and it was not what §19.1 asked for. The Bible specified a *recorded-response
fixture layer* — capture real model responses once, replay them deterministically
— which keeps the model's own reasoning in the loop. A rule engine replaces it.

Worse, the developer's own `.env` set `WARDEN_MOCK_AGENT=true`, so the default
local run exercised the rule engine rather than the agent.

### 2. Unit tests were silently calling a live model

Four test modules took minutes each and hung entirely when no model was
reachable. The cause was `_generate_report_and_memory`: any transition into a
terminal state constructs a real `ReporterAgent` and calls a live model, then
stores memory through a real embedding request.

This got worse mid-refactor. Agent classes had been imported *inside* the
functions that used them, so tests patched `app.agents.verifier.verifier
.VerifierAgent` and the function-local import resolved the patched attribute at
call time. Moving those imports to module scope — better style, and necessary to
make the milestone harnesses patchable — silently invalidated every one of those
patches. The suite went from 18 seconds to over ten minutes while quietly
calling Ollama, and **nothing failed**. It just got slow.

A test suite that breaks by getting slower rather than by going red is the worst
possible failure mode: it erodes trust in timings, and it hides the fact that
"passing" no longer means what it did.

## Decision

1. **The mock is deleted from `app/`.** `app/mcp/server.py` contains no test
   scaffolding, no environment-sniffing branches, and no `exec` call. Removing it
   also eliminated all 22 outstanding ruff errors in the module and let the
   `ignore_errors` mypy exemption be removed, so the file is now covered by both
   static gates like everything else.

2. **A real record/replay layer.** `scripts/record_agent_responses.py` runs a
   genuine investigation against a live model with a real injected fault and
   serialises every agent output, in order, to
   `tests/fixtures/recordings/<name>.json`. `tests/fixtures/agent_replay.py`
   replays that transcript. The distinction that matters: **a recording is a
   transcript, not a decision procedure.** It does not inspect the environment
   and cannot adapt its answer to the scenario, so it can exercise orchestration,
   transport and persistence deterministically without being able to fake
   diagnosis.

3. **E2E runs from `tests/`, not from a flag.** `tests/e2e/mcp_replay_server.py`
   installs the replay layer and then hands control to the real, unmodified MCP
   server. The harness spawns that module instead of `app.mcp.server`.

4. **Diagnosis is measured against a live model, never a fixture.**
   `tests/failure_injection/test_diagnosis_quality.py` injects each fault,
   investigates for real, and checks that Warden's final hypothesis names the
   injected fault. §18.3 suggested embedding similarity for this, and the first
   version used it, but a correct disk diagnosis scored 0.534 against a 0.55 pass
   mark while unrelated text scores about 0.43. `grading.py` now states each
   correct answer as an explicit rule, tested offline. These tests
   are marked `live_model` and skip cleanly when Docker or the model endpoint is
   absent, rather than passing vacuously.

5. **The unit layer is structurally offline.** `tests/unit/conftest.py` installs
   two autouse fixtures: one stubs terminal reporting and embedding, the other
   patches `httpx.AsyncHTTPTransport.handle_async_request` to raise. Tests that
   genuinely need either opt out with `@pytest.mark.uses_agents` or
   `@pytest.mark.uses_network`. `tests/unit/test_isolation_guards.py` asserts the
   guards actually fire, because a guard nobody verifies is a guard that quietly
   stops working.

6. **Patch where the name is used.** All agent patches target
   `app.orchestrator.orchestrator.*` — where the Orchestrator resolves them —
   rather than the defining module. This is standard `mock.patch` guidance and it
   is what makes module-level imports safe.

## Consequences

- **The unit suite runs in ~18 seconds and cannot reach the network.** A test
  that tries gets a named error identifying the URL it attempted, instead of a
  slow pass.
- **`pytest tests/unit` is honest again.** Green means the logic is right, not
  that a model happened to be reachable.
- **Deterministic CI and real evaluation are now separate concerns**, which is
  what §19.1 was describing. Fixtures make the E2E path reproducible; the
  failure-injection suite measures whether the agent can actually think.
- **Diagnosis tests can legitimately fail.** A scenario the model cannot
  diagnose is information about the system, not a broken test. That is a feature
  — the previous suite could not fail for that reason even in principle.
- **Recordings must be regenerated when prompts or schemas change materially.**
  A replay that diverges raises `RecordingExhaustedError` rather than silently
  drifting, so staleness surfaces as a failure.
- **The `live_model` suite is slow** — roughly 25 minutes per scenario on CPU.
  It is intended for a nightly or manual job, exactly as §19.1 anticipated, not
  for every pull request.
