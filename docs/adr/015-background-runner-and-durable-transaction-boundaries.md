# ADR 015: Background Investigation Runner and Durable Transaction Boundaries

## Status
Accepted

## Context

A full read of the repository after the ADR-014 sprint found that the static
gates were green and the unit suite passed, yet the paths a user actually
touches did not work. Each defect below was confirmed by reading the code and,
where noted, by a probe against the running system.

### The REST API never investigated anything

`POST /incidents` created an incident in `RECEIVED` and returned. Nothing called
`Orchestrator.investigate()`; only the MCP adapter did. The README quickstart and
the demo script both drove the system through this endpoint, so following either
left an incident in `RECEIVED` forever.

### The SSE stream never completed (probed)

`GET /incidents/{id}/stream` polled through one session held for the whole
stream. SQLAlchemy's identity map kept returning the `Incident` row it loaded
first, so the stream saw new transition rows but never the incident's new state.
A probe committed `RESOLVED` from another session; the stream still read
`RECEIVED`. It could only end at its 30-minute timeout.

### A verifier failure erased the record of a fix that had run

The approve path — REST and MCP alike — ran approval, the write tool, and the
verifier's model calls in one transaction, committed only at the end. If the
verifier raised (a model timeout, or `UnexpectedModelBehavior`, which had been
observed live), the transaction rolled back. The container had restarted, but the
write tool's audit row and the token's `approved` decision were gone, and the
incident read `AWAITING_APPROVAL` with a token that looked unused. That violates
Design Principle #4 and the append-only audit guarantee of §13.2.

### The loop-back edge led nowhere

A failed verification moved the incident to `INVESTIGATING` (§12.1) and then
nothing drove it. The fix-attempt counter lived on the `Orchestrator` instance,
and every request builds a new one, so "max fix attempts exceeded → ESCALATED"
could never fire. On REST, a write tool that reported failure skipped
verification entirely and stranded the incident in `VERIFYING`.

### Two tools had never worked against a real daemon

`DockerClientWrapper` called `client.get("system/df")` and `client.post(...)`.
`aiodocker.Docker` has neither method. Every call raised `AttributeError`, which
was caught and turned into an empty result: `get_disk_usage` reported zero bytes
in every environment, and `docker_prune` never pruned. Unit tests mocked the
wrapper itself, so they could not see it. This is the most plausible cause of the
failed live `disk_pressure` diagnosis.

### Security defects

- **`git_pull` argument injection (probed).** `remote` was placed into git's argv
  unchecked. `remote="--upload-pack=<cmd>"` executed `<cmd>`. A fixed argv does
  not prevent this, because git itself parses a leading `-` as an option. There
  was also no restriction on which repository could be pulled.
- **`docker_prune` was host-wide.** Docker's `containers/prune` removes every
  stopped container on the host, crossing the `target_` boundary of §14.1.
- **The Docker proxy denied `/system/df`** (`SYSTEM: 0`) and, with `POST: 1`
  plus `CONTAINERS: 1`, still permitted container creation.
- **The `<tool_output>` boundary could be closed from inside.** A log line
  containing `</tool_output>` ended the data region. The existing test named for
  this only counted the *opening* tag.

## Decision

### One background runner for both transports

`app/orchestrator/runner.py` adds `InvestigationRunner`: the in-process worker
§5.2 describes. It runs each investigation as an `asyncio` task in its own
session, at most one per incident, and holds strong references so tasks are not
garbage-collected mid-flight. REST and MCP both use it.

It owns the two lifecycle duties the transports would otherwise each reinvent:

- **Loop-back.** After a failed verification the approve endpoint asks the runner
  to resume the incident. The resumed investigation receives
  `previous_fix_attempts` — each executed fix, its promised outcome, and its
  verification verdict — so the Planner does not rediscover and re-propose the
  fix that just failed.
- **Restart survival (§19.2).** On shutdown, tasks are cancelled; a cancelled
  investigation stays in `INVESTIGATING`. On startup, the runner resumes every
  incident left in `RECEIVED` or `INVESTIGATING`. Only the API process does this,
  so a concurrently running MCP process does not double-resume.

`WARDEN_AUTO_INVESTIGATE` (default `true`) can turn this off, for the Week 3
harness and unit tests that drive the state machine by hand.

### Durable boundaries around the write tool

`Orchestrator.approve_and_execute` commits the approval decision, the write tool
call, and the move to `VERIFYING` **before** verification starts. If verification
then fails to run, the incident escalates with the reason recorded (§12.2)
instead of rolling back. Because the audit row survives, the single-use check in
`authorize_execution` keeps working: the token cannot re-run the fix.

### Counters come from the state history

`resume()` loads `verification_attempts` by counting transitions out of
`VERIFYING`. The limit is configurable as `WARDEN_MAX_FIX_ATTEMPTS` (default 3:
one fix and two loop-backs). It now holds across requests and restarts.

### Short write transactions

SQLite allows one writer. The investigation and verification loops previously
held a write transaction open across every model call — minutes on CPU — which
would block other incidents' writes. Both loops now commit before each model
call, and connections set `busy_timeout=30000` so a brief collision waits rather
than failing.

### Fresh reads for the stream

The SSE generator opens a short-lived session per poll, so every poll sees the
latest committed state.

### Tool and prompt hardening

- `git_pull`: `remote` must be a plain remote name and `branch` a plain branch
  name, validated in the input schema (so the Planner gets retry feedback); `--`
  ends option parsing; and the repository must be listed in
  `WARDEN_ALLOWED_GIT_REPOS`, checked before anything about the path is examined.
  The default is empty, which refuses every repository.
- `docker_prune` lists containers and deletes only those with the managed prefix
  that are `exited` or `dead`. Dangling images are pruned with Docker's
  dangling-only filter.
- `system_df` and image prune use aiodocker's `_query_json`; failures propagate,
  so a failed disk check is reported as a failure rather than as zero bytes.
- The proxy enables `SYSTEM`. The residual `POST` risk is documented in the
  compose file rather than claimed away.
- `neutralize_boundary` defuses smuggled `<tool_output>` and `<incident_trace>`
  tags in untrusted content. The Reporter's instructions are now its system
  prompt; the trace is the user message.

### An exhausted Verifier must still reach a verdict

Found live, after this ADR's other changes made the approve path runnable: the
Verifier spent its three diagnostic steps — the last on a guessed URL that
refused the connection — and never concluded. "No verdict" was recorded as
FAILED with empty evidence, although Postgres was healthy and the fix had worked.
The orchestrator now forces a verdict on the evidence gathered (as it already
does for the Planner), records the Verifier's explanation in the state history,
and the agents are given the operator-declared health endpoints
(`WARDEN_HEALTH_ENDPOINTS`) so they stop inventing URLs.

### Failure injection without source edits

The `bad_deploy` and `slow_death` scenarios rewrote the tracked file
`infra/target/backend-api/main.py`, and the diagnosis test called `inject()`
outside its `try/finally`, so a failed rebuild left a broken file in the
repository. The target backend now reads `FAULT_MODE` from its environment, and
the scenarios recreate the container with `TARGET_FAULT_MODE` set.

## Consequences

- The README quickstart and demo script describe a system that actually behaves
  as written.
- The audit trail records every write action that ran, whatever happens after it.
- The loop-back edge, the fix-attempt limit, and restart survival are exercised
  by unit tests (`tests/unit/test_lifecycle_runner.py`) instead of only by a
  hand-driven harness.
- `git_pull` is unusable until an operator allowlists a repository. That is
  deliberate: an approved token alone should not choose which directory changes.
- Concurrency is still single-process. Two Warden processes on one database would
  each run their own runner; the v2 worker split (§24) is where that is solved.
- The Docker proxy still grants container creation through `POST`. Removing that
  needs a proxy that can filter by path and method per container, which
  `tecnativa/docker-socket-proxy` cannot express. It remains the top item before
  any production use.
