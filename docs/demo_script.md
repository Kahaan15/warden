# Warden — Demo Script

A timed walkthrough (§29). Every step below has been executed end to end; the
timings assume `qwen2.5:7b` on CPU, which is the slow part — see
[Pacing](#pacing) before recording.

## Before you start

```bash
# 1. Model + embeddings
ollama pull qwen2.5:7b
ollama pull nomic-embed-text

# 2. The patient
docker compose -f infra/docker-compose.target.yml up -d --build

# 3. The tool (Warden + Prometheus + Grafana + cAdvisor + docker-proxy)
docker compose -f infra/docker-compose.yml up -d --build

# 4. Confirm both dependencies are actually reachable
curl -s localhost:8000/readyz | jq
# {"status":"ok","checks":{"database":true,"docker":true}}
```

If `/readyz` reports `docker: false`, stop — Warden cannot run a single tool in
that state, and the rest of the demo will not work. That check exists because an
earlier version reported `ok` while every tool call failed.

---

## 0:00–0:20 — What this is, and what it isn't

> "This isn't a chatbot that talks about infrastructure. It's an agent that
> investigates it, proposes a fix, waits for approval, applies it, verifies the
> outcome, and writes the postmortem."

Show `docs/diagrams/01-component-architecture.mmd` rendered, for three seconds.
Point at one thing only: **the Tool Registry sits between every agent and the
real world.** No agent touches Docker directly.

---

## 0:20–0:50 — A healthy system, then a real failure

```bash
docker ps --format '{{.Names}}\t{{.Status}}'
curl -s localhost:8000/tools | jq '.total, .write_tools[].name'
```

`GET /tools` is worth pausing on: it is the entire capability surface, and every
write tool is marked `requires_approval: true`. There is no hidden shell.

Now break it, on camera:

```bash
python scripts/inject_failure.py --scenario dependency_outage
```

---

## 0:50–1:30 — Autonomous investigation

Start the investigation and watch it work:

```bash
curl -s -X POST localhost:8000/incidents/ \
  -H "Authorization: Bearer $WARDEN_API_TOKEN" \
  -H "Idempotency-Key: demo-$(date +%s)" \
  -H 'Content-Type: application/json' \
  -d '{"goal": "my backend is failing"}' | jq

# then, in a second pane, stream it live
curl -N localhost:8000/incidents/<id>/stream
```

The stream emits `tool_call` frames as they are recorded. Narrate what it
chooses: it starts broad with `list_containers`, follows the anomaly into
`get_container_logs`, then checks the dependency. Confidence climbs across
turns — 0.3, 0.5, 0.7 — as evidence accumulates.

**This is the part to let breathe.** The agent is reasoning over real tool
output, not replaying a script.

---

## 1:30–2:00 — The approval gate

The incident stops at `AWAITING_APPROVAL`:

```bash
curl -s localhost:8000/incidents/<id> | jq '.state, .pending_approval'
```

Narrate *why* it stopped rather than acting:

> "It has a fix, and 0.7 confidence. It is not allowed to run it. Write tools
> require a single-use token scoped to this exact tool and these exact
> parameters."

Make it concrete — try to bypass it:

```bash
# a write tool called outside the gate simply refuses to run
python - <<'PY'
import asyncio
from unittest.mock import AsyncMock
from app.tools.registry import create_registry

async def main():
    tool = create_registry(AsyncMock()).get("restart_container")
    result = await tool.run(tool.spec.input_schema(container_name="target_postgres"))
    print(result.success, result.error)

asyncio.run(main())
PY
```

Point at `tests/unit/test_approval_gate.py`: ten tests, covering the direct
registry call, the Executor with no token, a forged token, replay, and
parameter-swap. Every route is closed, and the read/write boundary is enforced
by type — a Planner cannot even *name* a write tool in an investigation step.

---

## 2:00–2:20 — Approve, and the fix runs

```bash
curl -s -X POST localhost:8000/incidents/<id>/approve \
  -H "Authorization: Bearer $WARDEN_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"approval_token": "<token>", "decision": "approve"}' | jq
```

Show the container coming back in `docker ps`.

This call returns once verification finishes, which on CPU takes a few minutes:
the fix and its audit record are committed first, then the Verifier re-gathers
evidence. Keep the stream pane from the previous step open — it shows the
`EXECUTING_FIX → VERIFYING` transitions and the Verifier's tool calls live while
the request is still running.

If verification fails, the response says `"investigation_resumed": true`: the
incident has looped back to `INVESTIGATING` and a new investigation has already
started, told which fix was tried and why it did not verify.

---

## 2:20–2:50 — Verification is not optional

The state machine moves to `VERIFYING` automatically. The Verifier re-gathers
fresh evidence with read tools; it never trusts the executor's exit code.

Show the Grafana dashboard (`localhost:3000`) recovering in real time. Two
dashboards, deliberately separate: **Warden Health** and **Target Infra
Health** — the monitoring tool should never be a blind spot in its own
dashboards.

If you want to show the loop-back edge instead of the happy path, run:

```bash
python scripts/harnesses/week6_harness.py
```

That drives a scenario where the *first* fix is insufficient, and the state
machine loops `VERIFYING → INVESTIGATING` rather than declaring success. That
edge is the whole thesis of the project.

---

## 2:50–3:20 — Prove the grounding claim

```bash
curl -s localhost:8000/incidents/<id>/report | jq -r '.markdown' | head -40
```

Pick a claim in the timeline, note its `[tc_xxxxxx]` citation, then pull that
exact tool call out of the audit trail:

```bash
curl -s localhost:8000/incidents/<id> | jq '.tool_calls[] | select(.id=="tc_xxxxxx")'
```

Say the important part out loud:

> "Citations are not trusted because the prompt asks for them. They're checked
> in code — any ID that doesn't match a stored tool call is stripped and
> counted in `warden_ungrounded_citations_total`."

That metric exists because during a real run the model cited three tool calls
when only one had happened.

---

## 3:20–3:40 — The MCP angle

> "Everything you just saw is also available over the Model Context Protocol.
> Any MCP client can drive an investigation and approve a fix — but it cannot
> call `restart_container` directly. The MCP surface exposes capabilities, not
> raw infrastructure access."

Close on the repo, the Bible, and `docs/PROJECT_STATUS.md`.

---

## Pacing

Local CPU inference is the bottleneck: a six-step investigation against
`qwen2.5:7b` takes roughly 25 minutes wall-clock. Two honest options:

1. **Cut the wait.** Record the investigation separately and cut to the result.
   Say that you did.
2. **Shrink the problem.** `WARDEN_MAX_INVESTIGATION_STEPS=4` reaches a fix
   faster, at the cost of a less thorough investigation.

Do not demo the replay fixtures. `tests/fixtures/agent_replay.py` exists so CI
is deterministic; a demo that replays a recorded transcript while implying live
reasoning is the exact overclaim §26 warns against. Run the real model, or say
plainly that you are showing a recording.

## What to say if it fails on camera

Let it. An escalation is a real outcome, not a bug:

> "It didn't reach the confidence threshold, so it escalated instead of
> guessing. That's the designed behaviour — an agent that confidently proposes
> a bad fix under low confidence is worse than one that hands off."
