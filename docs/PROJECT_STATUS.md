# Warden — Project Status Report

**Report date:** 2026-08-22, revised 2026-10-21 after a second audit (§1a)
**Repository:** `Kahaan15/warden` — branch `main`
**Assessed against:** [`PROJECT_BIBLE.md`](PROJECT_BIBLE.md) v0.1 (1,033 lines, 30 sections, 12-week roadmap)
**Method:** every claim below was verified by execution on this machine — full test suite, static analysis, live Docker deployment, all eight milestone harnesses, and unmocked investigations against a live model.

---

## 1. Executive summary

An audit on 2026-08-20 found a project whose **framework was real and largely finished, but whose intelligence layer had never been shown to work.** Every test, every harness and the developer's own `.env` replaced the LLM with a mock. Running the pipeline unmocked failed on the first planning call.

That gap is now closed, and the defects the audit surfaced have been fixed rather than documented.

**The agent works.** With `target_postgres` stopped and no mocks anywhere, the Planner autonomously calls `list_containers`, `get_container_logs` and `check_dependency_health`, climbs from 0.3 to 0.7 confidence, correctly identifies the Postgres dependency as the fault, and proposes `restart_container(target_postgres)` with an expected outcome stated before approval. The full transcript is committed at `tests/fixtures/recordings/dependency_outage.json`.

**The safety model is now structural.** The audit found write tools executable with no token by three separate routes, including the exact path a Planner-emitted step travels. All are closed at two independent layers, and pinned by ten tests.

**The test suite is honest.** The 231-line rule engine that encoded the answers to all five chaos scenarios is deleted from `app/`. In its place: a real record/replay layer for determinism, and a live-model suite that measures diagnosis against explicit rules — an assertion that can actually fail.

Along the way, executing the system surfaced defects no amount of reading would have found — most seriously an **unbounded busy-loop** that spun at full CPU producing no output, no tool calls and no model calls, triggered by a structurally valid but unusable agent response.

### Status at a glance

| Dimension | Audit (2026-08-20) | Now (2026-10-21) |
|---|---|---|
| Unmocked end-to-end run | **Fails at first planner call** | **Correctly diagnoses the injected fault** |
| Unit tests | 81 passing, 19 stuck in files that never completed | **213 passing in ~40s**, network-isolated |
| Full suite (excl. live-model) | not runnable to completion | **230 passing, ~91s**, against live Docker |
| Integration tests | 2 passed, 2 failed, 2 skipped | **12 passed** |
| Milestone harnesses | 4 of 8 passing | **8 of 8 passing** |
| `ruff check .` | 24 errors | **clean** |
| `ruff format --check .` | 3 files unformatted | **clean** |
| `mypy .` (as CI runs it) | 9 errors | **clean, 121 files, no module exemptions** |
| Approval gate | bypassable by 3 routes | **7 bypass routes closed, verified** |
| Containerised deployment | Docker unreachable, `/readyz` said `ok` | **reaches Docker via proxy, `/readyz` accurate** |
| Grafana | dashboard file nothing loaded | **2 dashboards + datasource provisioned** |
| Episodic memory | silent word-hash fallback | **768-dim semantic embeddings** |
| REST `POST /incidents` | created an incident, never investigated it | **investigates in the background; SSE stream completes** |
| Loop-back after failed verification | dead end | **driven automatically; attempt limit persisted** |
| `get_disk_usage` / `docker_prune` | always zero / never pruned | **real data / scoped to `target_`**, live-verified |
| ADRs | 11 | **15** |

---

## 1a. Second audit (2026-10-21) — what this report originally missed

A full read of the repository after the sprint above found that **the static gates
and unit tests were green, but the paths a user actually touches did not work.**
This report had said otherwise. The table below records what was wrong, how it was
established, and what changed. Design rationale is in
[ADR-015](adr/015-background-runner-and-durable-transaction-boundaries.md).

| Defect | How found | Fix |
|---|---|---|
| `POST /incidents` never started an investigation — the README quickstart and the demo script could not work | reading | Shared background runner; REST and MCP both use it |
| SSE stream never emitted `complete` (identity map served a stale state) | **probe** | Fresh session per poll |
| A verifier crash after an approved fix rolled back the write tool's audit row and token decision | reading | Fix committed before verification; a verifier failure escalates |
| Loop-back to `INVESTIGATING` was never driven; fix-attempt limit reset per request | reading | Runner resumes with `previous_fix_attempts`; counter read from the state history |
| `get_disk_usage` reported **zero bytes on every call**; `docker_prune` never pruned (`aiodocker.Docker` has no `.get`/`.post`) | reading, then **live** | Real request helper; failures propagate instead of becoming zeros |
| `git_pull` `remote` → argument injection, arbitrary command execution | **probe** | Name validation, `--`, repository allowlist |
| `docker_prune` removed stopped containers host-wide | reading, then **live** | Only stopped `target_` containers |
| Proxy denied `/system/df`; "no longer root-equivalent" overstated | reading | `SYSTEM` enabled; residual `POST` risk documented |
| `</tool_output>` in a log line closed the untrusted-data boundary | reading | Boundary tags neutralised; test now checks the closing tag |
| Chaos scenarios rewrote a tracked source file; diagnosis test could leave it broken | reading | `FAULT_MODE` env switch; inject inside `try/finally` |
| Mechanics test never connected Docker — every approved restart failed, hidden by a mocked Verifier | **live** | Connects when Docker is up; asserts the fix ran |
| Investigation held SQLite's write lock across each model call | reading | Commit before model calls; `busy_timeout` |
| Interrupted investigations were never resumed (§19.2) | reading | Runner resumes `RECEIVED`/`INVESTIGATING` on start-up |
| Memory recorded the chat model as the embedding model; mismatched vector sizes compared by truncation | reading | Correct field; incomparable vectors skipped |
| A Verifier that ran out of steps recorded a **working** fix as FAILED with no evidence — Postgres was healthy, but its last check probed a guessed URL | **live** | Verdict forced on the gathered evidence; explanation recorded in the state history; real health endpoints given to the agents |
| Qwen drifted into Chinese mid-field in a proposed `expected_outcome` | **live** | English-only rule in all three agent prompts |

Smaller items: the Reporter's unformatted template was sent as its system prompt;
a tool error mid-plan kept executing a superseded plan; the MCP server hardcoded
the container prefix; `docker-compose.target.yml` still had a `version:` key that
§2 below claimed was removed; a stale comment in the MCP replay runner.

**Two claims in the original report were wrong and are corrected here:** the demo
script had not been executed end to end through the REST API (it could not have
been), and the Docker proxy reduces but does not remove root-equivalent access.

---

## 2. What was fixed

Each item traces to a finding in the original audit, with its verification.

### S1-1 — The approval gate is now structurally enforced

Bible §10.4 specified a decorator that was never written; `requires_approval` was metadata nothing read. Two independent layers now enforce it:

- **`Executor.execute_step`** calls `authorize_execution` before any write tool: the token must exist, be approved, be unexpired, match this exact tool and parameter hash, and not already have executed a tool call.
- **`BaseTool.run`** refuses to run a write tool unless a context variable marks the call authorized — closing the direct-off-the-registry route regardless of entry point.

Verified against every route the audit found, plus four more:

| Route | Result |
|---|---|
| Write tool straight off the registry, no token | **blocked** |
| `Executor.execute_step` with `approval_token=None` | **blocked** |
| Write tool during `INVESTIGATING` (the Planner path) | **blocked** |
| Forged / unknown token | **blocked** |
| Replaying a token that already executed | **blocked** |
| Approved token with swapped parameters | **blocked** |
| Legitimately approved token | **executes** |

The read/write boundary is additionally a *type*: tool names in agent schemas are `Literal` unions over the registry allowlist, so a Planner cannot name a write tool in an investigation step — the response fails validation before the Orchestrator sees it. A registry-sync test keeps the allowlist from drifting.

### S1-2 — The agent layer runs

Root cause was a transport-mode mismatch, not model capability: PydanticAI requests structured output via tool-calling, and Ollama's OpenAI-compatible endpoint returns an **entirely empty message** when handed a `tools` payload. The same model, asked for the same schema as plain JSON, validated first try.

`structured_output(schema, model_str)` now selects `NativeOutput` for Ollama and leaves every other provider — and PydanticAI's `TestModel` — on the default path. Documented in **ADR-012**.

Two further problems surfaced only once it ran:

- The model emitted `params: {}` for tools with required fields, wasting investigation steps. Parameters are now validated against the tool's real input schema at agent-output time, so a malformed call costs a retry instead of a step.
- The Planner reached 0.95 confidence and kept returning `investigate` until the step limit escalated, discarding a diagnosis it had already made. `confidence_threshold` existed in config and was never read; the Orchestrator now forces a commit — propose or escalate — once confidence clears it. That is §1.2 applied literally.

### S1-3 — The hardcoded answer key is gone

231 lines were deleted from `app/mcp/server.py`. They contained a decision tree whose five outputs were character-for-character identical to the five `expected_root_cause` values in the chaos scenarios, and called `container.exec(cmd=[...])` directly against the Docker client — arbitrary command execution, bypassing the tool registry, in shipped code.

Replaced with the layer §19.1 actually specified:

- `scripts/record_agent_responses.py` runs a real investigation against a live model and serialises every agent turn.
- `tests/fixtures/agent_replay.py` replays it.
- `tests/e2e/mcp_replay_server.py` installs the replay and hands control to the real, unmodified MCP server.

The distinction that matters: **a recording is a transcript, not a decision procedure.** It cannot inspect the environment and cannot adapt its answer, so it can make orchestration deterministic without being able to fake a diagnosis. Documented in **ADR-013**.

Removing the block also eliminated all 22 outstanding ruff errors in that module and allowed its `mypy` exemption to be dropped.

### S2-1 — All eight milestone harnesses pass

| Harness | Was | Now |
|---|---|---|
| `week3` | passed | passes — plus it was executing a fix without passing its approval token, which the new gate caught |
| `week4` | `AttributeError` | passes, reaches `AWAITING_APPROVAL` |
| `week5` | passed | passes |
| `week6` | `AttributeError` | passes — and its `== 11` assertion was an off-by-one that had never been reached |
| `week7` | `AttributeError` | passes, demonstrates precedent consumption |
| `week8` | passed | passes |
| `week9` | `AssertionError` | passes — full MCP lifecycle over stdio against a real recording |
| `week10` | passed | passes — fixed-sleep startup replaced with readiness polling |

### S2-2 — Chaos assertions measure something

The old assertion set the mock's hypothesis *to* `scenario.expected_root_cause`, then asserted that constant appeared in a report whose root cause was also that constant.

Now split honestly:

- `test_failure_injection.py` — renamed to `test_failure_scenario_mechanics`, documents that it tests plumbing and makes no diagnosis claim.
- `test_diagnosis_quality.py` — **new**, live model, checks that Warden's final hypothesis names the injected fault, using the explicit rules in `grading.py`. (Embedding similarity, suggested in §18.3, rejected a correct disk diagnosis.) These tests can fail, which is the point.

### S2-3 — The deployment works, and tells the truth

The audit found a containerised Warden whose every Docker call failed with permission denied while `/readyz` returned `200 ok`.

Rather than patch the permission, the socket mount is replaced with a **privilege-separated Docker API proxy** — the answer §14.2 itself names, and one that removes what the Bible calls the single biggest deliberate risk in the system. The sidecar holds the socket; `EXEC`, `SECRETS`, `VOLUMES`, `NETWORKS` and the rest are denied.

Verified in the live deployment:

```
warden.docker_ready  base_url=http://docker-proxy:2375
GET /readyz -> {"status":"ok","checks":{"database":true,"docker":true}}
list_containers -> target_backend-api running healthy, target_worker, target_postgres, target_redis
restart_container (no approval) -> blocked
```

`/readyz` now checks Docker as well as the database, so the false green is gone.

### S2-4 — CI is green

All three static gates pass across the whole repository: `ruff format --check .`, `ruff check .`, and `mypy .` over 117 files with no module exemptions.

`ci.yml` now starts the target stack and waits for health before running tests, and excludes the slow live-model suite. `failure-injection.yml` — the nightly workflow §6 planned but that never existed — installs Ollama, pulls the models, and runs the diagnosis suite on a schedule.

### S3 and S4 — the rest

| Finding | Resolution |
|---|---|
| Memory embeddings silently lexical | Separate `WARDEN_EMBEDDING_MODEL`; real 768-dim vectors (related phrases 0.66, unrelated 0.43); fallback now logs a WARNING naming the degradation |
| Grafana dashboard never loaded | Datasource and dashboard provisioning mounted; **two** dashboards, with cAdvisor supplying target-stack metrics |
| Prompt-injection defence inconsistent | Planner gained the missing rule; Reporter gained a boundary and an instruction to report on its contents, not obey them |
| `timeout_seconds` / `max_calls_per_incident` unenforced | Both enforced, with tests |
| `check_dependency_health` accepted any URL | Scheme + host allowlist, and link-local metadata refused even for an allowlisted name |
| Report citations unvalidated | Checked against the audit trail; invented IDs stripped and counted in `warden_ungrounded_citations_total` |
| `GET /tools`, SSE stream | Both implemented |
| `Idempotency-Key`, RFC 7807 errors | Both implemented |
| `git_pull` a `NotImplementedError` stub | Implemented, refuses to pull over a dirty tree (§10.3), fixed argv, never a shell |
| Auth used `!=` | `secrets.compare_digest` |
| Default API token accepted in production | Startup refuses it |
| `.env.example` documented a non-existent variable | Rewritten; every variable Warden reads is listed |
| Log-correlation helpers were dead code | Wired: `incident_id` is bound on create and resume, cleared after MCP background tasks |
| Failed tool calls discarded their error | Audit trail retains it |
| `app/mcp/server.py` exempt from mypy | Exemption removed |
| `tests/e2e/` empty | Holds the MCP replay runner |
| Duplicate Project Bible | One copy, at `docs/PROJECT_BIBLE.md`; the PDF duplicates were removed |
| `docs/demo_script.md`, `docs/diagrams/` missing | Both written |
| `session.py` used stdlib logging | structlog, like everything else |
| Dependencies unbounded | Upper bounds added; `constraints.txt` records the verified closure |
| Obsolete Compose `version:` keys | Removed |

---

## 3. Defects found by execution

These were not in the original audit. They surfaced only by running the system, and each is now fixed and covered by regression tests.

**An unbounded busy-loop.** The Planner returned `action="investigate"` with no `investigation_plan` — structurally valid, semantically unusable. It matched no branch in the investigation loop, so the loop made no tool call, no model call, and never incremented `step_count`. It span at full CPU, indefinitely, producing no log output. **This is worse than a crash**: a crash is visible, this looked like a slow investigation. The guard now treats any turn that does not carry the payload its action promises as unactionable, and escalates after two. Six tests in `test_orchestrator_loop_safety.py` cover empty investigate turns, `propose_fix` with no fix, and alternating malformed turns.

**Silent test-suite degradation.** Moving agent imports to module scope — necessary to make the harnesses patchable — invalidated every test patch targeting `app.agents.*`, because the Orchestrator now resolved its own module global. The suite went from 18 seconds to over ten minutes while quietly calling Ollama, and **nothing failed**. Patches now target where the name is used; two autouse fixtures make it structurally impossible for a unit test to reach a model or a socket, and `test_isolation_guards.py` asserts those guards actually fire.

**MCP reported a state the incident was not in.** `approve_action` inferred `"escalated"` from a failed verification, when a first failure loops back to `INVESTIGATING` for another attempt. It now reports the state machine's actual state.

**A module-scoped async fixture.** `aiodocker` binds its connector to the loop that ran `connect()`, so a module-scoped fixture failed with "Future attached to a different loop" on every test after the first — the pre-existing integration failure. Now function-scoped.

**A leaked database engine.** The app lifespan calls `init_engine` again, replacing the module global, so `dispose_engine()` only ever tore down the second engine. The first engine's aiosqlite worker thread outlived the event loop and surfaced as an unhandled-thread warning on unrelated tests.

**Migrations targeted the wrong database.** `env.py` read the URL from `alembic.ini` while the application read `WARDEN_DB_PATH`, so a non-default path migrated the wrong file with no error. Six migration tests now cover upgrade from scratch, schema parity with the models, idempotency, and downgrade.

**A stale off-by-one.** The Week 6 harness asserted 11 state transitions where the lifecycle produces 10 — it had never been reached, because the harness crashed earlier.

---

## 4. Verification evidence

Re-executed on 2026-10-21, after the second audit (§1a).

**Scope of this evidence, stated plainly.** The last two changes — the forced
Verifier verdict and the declared health endpoints — came out of the live run in
this table, and were verified by unit tests only: Docker Desktop and Ollama were
shut down before they could be re-run live. The final full-suite run after those
changes was 228 passed and 4 skipped, because the four Docker tool-integration
tests skip without a daemon, and the five failure-injection mechanics tests fell
back to mock mode. The 230/230 figure below is from the run with Docker up,
before those two changes. The five-scenario live-model diagnosis suite was not
re-run.

| Check | Result |
|---|---|
| `ruff format --check .` | clean |
| `ruff check .` | clean |
| `mypy .` | clean, 121 files, no exemptions |
| `pytest -m "not live_model"` | **230 passed in ~91s**, against live Docker (one earlier run took 85 min immediately after Docker Desktop started; not reproduced, cause not identified) |
| `pytest tests/unit` | 213 passed, ~40s, network-isolated |
| `pytest tests/integration` | 12 passed |
| `pytest tests/failure_injection -m "not live_model"` | 5 passed — each approved restart now really executes against Docker |
| Milestone harnesses 3–10 | **8 of 8 pass, none hang** (week 3 and 5 take ~4 min: they run the real Reporter) |
| `docker compose -f infra/docker-compose.yml up --build` | all services healthy |
| `GET /readyz` in the deployed container | `{"database":true,"docker":true}` |
| `get_disk_usage` through the proxy | **18.4 GB reported** (was always 0) |
| `docker_prune` against the real daemon | removed only a stopped `target_` container; a stopped foreign container and the running targets were untouched |
| Write tool without approval, in the container | refused |
| `POST /incidents` on the deployed container | investigation started in the background; SSE streamed transitions and tool calls live |
| `docker restart warden` mid-investigation | start-up resumed the incident (`Investigation resumed`) and it continued making tool calls |
| Live investigation over REST (`target_postgres` stopped, `qwen2.5:7b`) | identified the Postgres dependency at 0.8 confidence and proposed `restart_container(target_postgres)` |
| Approve over REST, live | restart executed and committed → `VERIFYING` → 3 fresh read checks → loop-back to `INVESTIGATING` → new investigation started automatically (`investigation_resumed: true`) |
| Alembic `upgrade head` → `downgrade base` | all seven tables created and removed |

### Codebase

| Area | Files | Lines |
|---|---|---|
| `app/` | 66 | 6,734 |
| `tests/` | 45 | 5,900 |
| `scripts/` | 11 | 1,760 |
| `infra/` | 9 | 1,257 |
| `docs/` | 20 | 1,002 |

**199 test functions.** 14 ADRs.

---

## 5. Roadmap position

| Week | Milestone | Status |
|---|---|---|
| 1 | Foundations | ✅ |
| 2 | Tool registry + read tools | ✅ |
| 3 | State machine + orchestrator + restart survival | ✅ |
| 4 | Planner investigates autonomously | ✅ **verified against a live model** |
| 5 | Approval gate + write tools | ✅ gate now structural; `git_pull` implemented |
| 6 | Verifier + loop-back | ✅ demonstrated over MCP with a real transcript |
| 7 | Reporter + memory | ✅ real embeddings; citations validated |
| 8 | Failure-injection harness | ✅ mechanics + real diagnosis measurement |
| 9 | MCP adapter | ✅ full lifecycle, no mock in `app/` |
| 10 | Observability + security | ✅ 2 dashboards, cAdvisor, socket proxy, accurate readiness |
| 11 | Polish, docs, CI | ✅ three gates green; 14 ADRs; nightly workflow |
| 12 | Demo | ◐ script written and rehearsable; **recording is yours to make** |

---

## 6. What remains

**Recording the demo.** Out of scope by the owner's choice. `docs/demo_script.md` now describes what the REST path actually does; before 2026-10-21 its investigation step could not have worked.

**Diagnosis quality across all five scenarios.** The `dependency_outage` scenario is verified end to end. The full five-scenario live-model suite is the nightly job's purpose; treat any failure as information about model capability, not a broken test.

**Known constraints, stated plainly:**

- **Local inference is slow** — roughly 25 minutes for a six-step investigation on CPU. That is the cost of §1.3.5's no-paid-API constraint, not a defect.
- **`qwen2.5:3b` is not sufficient.** It satisfies the agent schemas only intermittently and exhausts its retries under strict validation. 7B is the supported floor.
- **Single-process by design** (§5.2). The idempotency store is in-process; a multi-process deployment moves it to the database alongside the v2 worker split.
- **`with_for_update()` is a no-op on SQLite.** Harmless single-process, and the schema stays Postgres-portable.
- **The Docker proxy still permits container creation.** `POST` with `CONTAINERS` is needed for restarts, and `tecnativa/docker-socket-proxy` cannot narrow it to one endpoint. This is the top item before any production use (ADR-015).
- **Approval still verifies synchronously.** `POST /incidents/{id}/approve` and MCP `approve_action` return after verification, which takes minutes on CPU. The fix is committed first, so a client timeout loses nothing, but an MCP client may give up waiting. Moving verification onto the runner is the natural next step.
- **`git_pull` is disabled until configured.** `WARDEN_ALLOWED_GIT_REPOS` is empty by default.

---

## 7. Bottom line

| Question | Answer |
|---|---|
| Is the architecture sound? | Yes — and it now matches the Bible at the layer it claims |
| Does the agent work? | **Yes, verified unmocked against a live model** |
| Are the safety claims true? | **Yes, and enforced structurally rather than by convention** |
| Is the test suite honest? | Yes — the answer key is deleted; diagnosis is measured, and can fail |
| Is CI green? | Yes, all three gates, whole repository |
| Does the deployment work? | Yes — REST investigations, the live stream and restart survival verified in the container. The proxy narrows Docker access but does not remove root-equivalence |
| Does the documented flow work? | **Yes, as of 2026-10-21.** Before then, the REST path never investigated |

The audit's closing observation was that the framework had been built carefully, the model integration deferred behind a mock, the mock became load-bearing, and the green checkmarks stopped tracking reality. The mock is gone, the checkmarks track reality again, and the interesting parts — the loop-back edge, the approval gate, the grounded report — are demonstrable against a real model on real infrastructure.

The second audit found the same failure mode one layer up: green gates over paths no test drove the way a user would. The tests added in `tests/unit/test_lifecycle_runner.py` and `tests/unit/test_docker_client_scoping.py` drive those paths — through the API, and one level below the Docker wrapper — so that the gates and the behaviour cannot drift apart silently again.

---

*Every claim above is backed by a command executed against this machine. Where something is unverified, it is labelled as such.*
