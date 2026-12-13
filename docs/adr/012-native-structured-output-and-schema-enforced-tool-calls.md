# ADR 012: Native Structured Output and Schema-Enforced Tool Calls

## Status
Accepted

## Context

Until now no Warden run had ever exercised the agent layer against a live model.
Every test, every milestone harness, and the developer's own `.env` replaced the
LLM with a mock, so the Planner/Verifier/Reporter pipeline was code-complete but
unverified. The first unmocked run failed immediately:

```
UnexpectedModelBehavior: Exceeded maximum output retries (5)
```

Investigation established three distinct defects, in order of discovery.

### 1. PydanticAI's default structured-output mode does not work against Ollama

PydanticAI obtains structured output by declaring the target schema as an
OpenAI-style tool and requiring a tool call. Probing the endpoint directly
showed that Ollama's OpenAI-compatible `/v1/chat/completions` returns an
**entirely empty message** — no `content`, no `tool_calls` — whenever a `tools`
payload is present. Reproduced with `tool_choice` unset, `"auto"` and
`"required"`.

The same model, asked for the same 4,470-character schema as plain JSON,
returned output that validated against `PlannerResponse` on the first attempt.
So this was never a model-capability limit; it was a transport-mode mismatch.
PydanticAI saw nothing to validate, retried five times, and raised.

### 2. Unconstrained schema fields let semantically invalid output validate

Switching to native JSON-schema output produced a response that *validated* but
was meaningless: `action='check_health'`, a value that is not one of the three
actions the Orchestrator dispatches on. `PlannerResponse.action` was typed as a
bare `str`, as were `ToolStep.tool_name` and `ProposedFix.tool_name`. A model
could name a tool that does not exist — and, more seriously, an investigation
step could name a **write** tool, which the Executor would happily run with no
approval token.

### 3. Missing required parameters silently burned investigation steps

With the above fixed, the model produced well-formed plans but repeatedly
emitted `params: {}` for tools with required fields (`get_container_logs`
without `container_name`). The Executor rejected each call at its own input
schema — correct behaviour — but only *after* the step had been counted.
Three of four steps in one run were wasted this way, and the investigation
escalated on the step limit without ever reaching a fix.

Marking required parameters in the prompt and adding an explicit instruction
was tried first. It did not hold: `qwen2.5:3b` kept emitting empty params.

## Decision

1. **Model-aware structured-output mode.** `structured_output(schema, model_str)`
   returns `NativeOutput(schema)` for `ollama:` models and the bare schema
   everywhere else. Native JSON-schema output is what works against Ollama;
   every other provider — and PydanticAI's `TestModel`, which does not implement
   native structured output at all — keeps the default tool-calling path. The
   choice is made where the model is selected, not hardcoded per agent.

2. **`Literal` types for every tool name and action.** `app/tools/names.py`
   defines `ReadToolName` and `WriteToolName` as `Literal` unions. Investigation
   and verification steps accept only `ReadToolName`; `ProposedFix` accepts only
   `WriteToolName`. `action` fields are `Literal` unions of the values the
   Orchestrator actually dispatches on. Because the registry is a static
   allowlist (§10.2) with no dynamic loading, expressing it as a type is sound.
   `tests/unit/test_registry.py` asserts the Literals match what
   `create_registry()` registers, so the duplication cannot rot.

3. **Tool parameters validated at agent-output time.** `app/tools/schemas.py`
   builds `{tool_name: input_schema}` from the tool classes themselves (`spec`
   is a class attribute, so no Docker client is needed). `ToolStep`,
   `ProposedFix` and `VerificationStep` each run a `model_validator` that
   validates `params` against the real tool schema. A missing required field now
   fails agent-output validation, so PydanticAI retries with the error fed back,
   instead of the Executor rejecting a step that has already been spent.

4. **`qwen2.5:7b` is the supported default.** `qwen2.5:3b` satisfies the schemas
   only intermittently; under strict validation it exhausts its retries. 7B
   satisfies them consistently. This is recorded as a floor, not a preference —
   §1.3.5 requires the architecture not assume a frontier model, and a 7B model
   running locally on CPU still honours that.

5. **Confidence policy belongs to the Orchestrator, not the prompt.** The
   Planner would reach 0.95 confidence and keep returning
   `action='investigate'` until the step limit escalated the incident, throwing
   away a diagnosis it had already made. `confidence_threshold` existed in
   config but was never read. The Orchestrator now forces a commit — propose a
   fix or escalate — as soon as the hypothesis clears the threshold. This is
   §1.2 applied literally: the LLM proposes, the system disposes.

## Consequences

- **The agent layer runs.** Against a live `qwen2.5:7b` with `target_postgres`
  stopped, the Planner autonomously called `list_containers`,
  `get_container_logs`, `check_dependency_health` and `get_disk_usage`, and
  reached 0.95 confidence on *"The Postgres database is likely not accessible
  ... causing the backend API to fail"* — the correct root cause, with no mock
  in the loop.
- **The read/write boundary is now type-enforced at the agent edge.** A Planner
  cannot name a write tool in an investigation step; the schema rejects it
  before the Executor is reached. This complements, and does not replace, the
  approval gate at the tool layer.
- **Invalid output costs a retry rather than a step.** Investigation steps are
  now spent only on calls that are structurally capable of succeeding.
- **Local CPU inference is slow.** A six-step investigation against 7B takes
  roughly 25 minutes. Acceptable for a demo and for failure-injection runs, but
  it rules out live model calls in unit tests (see ADR-013).
- **Adding a tool now requires three edits** — the tool module, the registry,
  and `names.py`. The registry-sync test makes forgetting the third a test
  failure rather than a runtime surprise.
