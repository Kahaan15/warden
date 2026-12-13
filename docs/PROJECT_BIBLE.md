# WARDEN — Project Bible
### An Autonomous AI Site Reliability Engineer, Exposed as an MCP Server

*Working name: Warden (formerly "AI SRE Copilot" / "MCP Homelab Ops Copilot"). This document is the single source of truth for the project — architecture, design decisions, roadmap, and rationale. Treat it as living documentation: update it as decisions change, and let git history of this file itself become part of your engineering narrative.*

**Version:** 0.1 (pre-implementation)
**Owner:** Kahaan
**Status:** Design phase — no code written yet, intentionally

---

## Table of Contents

1. [Vision & Philosophy](#1-vision--philosophy)
2. [Problem Statement](#2-problem-statement)
3. [Existing Solutions & How Warden Is Different](#3-existing-solutions--how-warden-is-different)
4. [Complete System Architecture](#4-complete-system-architecture)
5. [Every Service, Explained](#5-every-service-explained)
6. [Complete Folder Structure](#6-complete-folder-structure)
7. [API Design](#7-api-design)
8. [Agent Architecture](#8-agent-architecture)
9. [MCP Integration Strategy](#9-mcp-integration-strategy)
10. [Tool Registry Design](#10-tool-registry-design)
11. [Memory System](#11-memory-system)
12. [State Machine](#12-state-machine)
13. [Database Schema](#13-database-schema)
14. [Docker Architecture](#14-docker-architecture)
15. [Logging Strategy](#15-logging-strategy)
16. [Observability](#16-observability)
17. [Security Model](#17-security-model)
18. [Failure Injection Plan](#18-failure-injection-plan)
19. [Testing Strategy](#19-testing-strategy)
20. [Coding Conventions](#20-coding-conventions)
21. [Git Workflow](#21-git-workflow)
22. [Development Roadmap (Week-by-Week)](#22-development-roadmap-week-by-week)
23. [Production Deployment](#23-production-deployment)
24. [Future Roadmap (v2, v3)](#24-future-roadmap-v2-v3)
25. [Interview Questions You Should Be Able to Answer](#25-interview-questions-you-should-be-able-to-answer)
26. [Things to Absolutely Avoid](#26-things-to-absolutely-avoid)
27. [Resume Bullets](#27-resume-bullets)
28. [README Plan](#28-readme-plan)
29. [Demo Script](#29-demo-script)
30. [Stretch Goals](#30-stretch-goals)

---

## 1. Vision & Philosophy

### 1.1 The one-sentence vision

Warden is an AI operations engineer — not a chatbot that talks about your infrastructure, but an agent that investigates it, reasons over real signal, proposes and (with approval) executes fixes, verifies the outcome, and writes the postmortem, exposed the same way a human SRE would be: as a set of *tools* other systems and agents can call, via MCP.

### 1.2 Why "not a chatbot" is the load-bearing sentence in this document

Every design decision in this bible traces back to one discipline: **the LLM proposes, the system disposes.** Warden's core intellectual property is not "an LLM that knows about Docker" — every AI vendor ships that now (see Section 3). Warden's actual engineering content is:

- A **planner** that decomposes a vague goal ("my backend is failing") into a bounded, typed investigation plan
- An **executor** that can only act through an **allowlisted, schema-validated tool layer** — never arbitrary shell
- A **verifier** that treats every fix as a hypothesis to be *disproven*, not a task to be marked done
- A **reporter** that produces an audit trail good enough to survive being read by someone angry about downtime
- All of it exposed as **MCP tools**, so the "client" isn't a bespoke chat UI you built — it's any MCP-compatible agent, including your own future tooling

If you remove the LLM from Warden, you should still have a working, useful — if manual — investigation framework with typed tools, a state machine, and an audit log. The LLM's job is to *drive* that framework intelligently, not to *be* the framework. That's the difference between an agent and a wrapper, and it's the thing that should come through in every section below.

### 1.3 Design principles (non-negotiable, referenced throughout this doc)

1. **No arbitrary shell execution, ever.** Every action the agent can take is a named, typed, allowlisted tool function with its own validation and its own audit log entry.
2. **Read is free, write requires approval.** Read-only investigation tools run autonomously. Any tool that mutates state (restart, prune, git pull) requires explicit human approval before execution, no exceptions, no "trust me" flag.
3. **Verification is mandatory, not optional.** A fix without a post-fix verification step is not a fix, it's a guess. The state machine literally cannot reach "resolved" without passing through "verifying."
4. **Every claim the agent makes must be traceable to a tool call.** If the report says "memory usage spiked at 14:32," there must be a stored tool-call record with that timestamp backing it. No narrative invention.
5. **Local-first, free-first.** Everything must run on a laptop or a single free-tier VM. No paid APIs. Ollama + a small open model (Qwen) is the default brain; the architecture must not assume a frontier hosted model.
6. **The system should be boring under the hood and interesting at the edges.** State machines, allowlists, and audit logs are boring, deliberately. The interesting part is watching a genuinely underspecified problem ("my backend is failing") get decomposed and solved safely. Boring infrastructure is what makes an impressive demo *trustworthy* instead of just flashy.


---

## 2. Problem Statement

### 2.1 The problem, precisely

When a service breaks, the actual work an SRE does is repetitive and mechanical about 80% of the time: check the logs, check resource usage, check recent deploys, check dependency health, form a hypothesis, test it cheaply, escalate if wrong. The remaining 20% — genuine novel judgment — is where humans add real value. Today, tooling doesn't split this cleanly:

- **Dashboards** (Grafana, etc.) surface data but require a human to do 100% of the reasoning.
- **Alerting** (Prometheus Alertmanager) tells you *that* something's wrong, never *why*.
- **Runbooks** encode the mechanical 80% as static documents a tired human has to read and execute by hand at 2am.
- **AI chat assistants** (including Docker's own Gordon — see Section 3) can reason about your environment conversationally, but the ones with real execution power are single-session, single-operator tools tied to one vendor's UI — not a standalone, embeddable, auditable service other systems can call into.

### 2.2 What "solved" looks like

A user (or another agent) states a goal in plain language: *"My backend is failing."* Warden:
1. Investigates using only read tools, autonomously, no approval needed
2. Forms and iteratively refines a root-cause hypothesis, discarding hypotheses that don't survive evidence
3. Proposes a specific fix with a specific tool call and its blast radius, and stops to ask approval before anything destructive
4. Executes the approved fix
5. **Verifies** the system actually recovered — not just that the command exited 0
6. Writes a structured, evidence-linked incident report
7. Stores the whole episode as memory it can retrieve next time something rhymes with it

### 2.3 Why this problem, specifically, for a portfolio

It sits exactly at the intersection of the three things worth signaling on a resume for AI/backend roles: **agentic AI done with engineering rigor** (planner/executor/verifier, not a prompt loop), **real systems programming** (Docker, async, state machines, observability), and **production judgment about safety** (allowlisting, approval gates, audit logs) — which is the specific thing separating "can prompt a model" from "can be trusted to build agentic systems that touch real infrastructure."

---

## 3. Existing Solutions & How Warden Is Different

Be honest and specific here — a vague "nothing like this exists" claim is the fastest way to lose credibility with a technical reviewer. Several real, well-funded tools already operate in this space. Your job is to know them cold and articulate precisely where Warden's design choices diverge and why.

### 3.1 The landscape as of mid-2026

**Docker Gordon** — Docker's own AI agent, GA as of Desktop 4.74 (May 2026). Gordon has shell access, Docker CLI access, and filesystem access; it inspects logs, container state, and Compose files, then proposes fixes you approve before execution. Notably, after a February 2026 prompt-injection disclosure (a malicious image label could hijack Gordon's instructions and route commands through the MCP Gateway), Docker shipped a mandatory human-in-the-loop system — every shell command, file write, and Docker operation is shown before it runs, and permissions reset every session. Gordon is explicitly *not* meant to act autonomously, and it's scoped to Docker-workflow debugging, Dockerfile generation, and routine container ops — not incident root-causing across logs+metrics+deploy-history with a formal hypothesis-verification loop.

**Docker MCP Toolkit / MCP Catalog** — a Docker Desktop feature (300+ verified, containerized MCP servers, one-click connect to Gordon, Claude, Cursor, etc., with OAuth handling and image signing/SBOM). This is *infrastructure Warden should build on top of*, not a competitor — Warden's own tool layer can be exposed as an MCP server compatible with this exact ecosystem.

**Docker Agent** — a separate, newer, open-source framework for defining teams of AI agents in YAML, general-purpose (not Docker-specific), runnable from the terminal, usable with Docker Model Runner as a local model provider.

**Docker Sandboxes** — isolated microVM environments for running coding agents (Claude Code, Codex, Copilot, Gemini, Docker Agent) safely. Isolation layer, not an SRE brain.

**Generic AIOps vendors** (PagerDuty AIOps, incident.io, BigPanda, and newer entrants like Cleric/Resolve AI) — real, funded, enterprise-oriented, cloud-hosted, expensive, closed-source, and designed for large-scale cloud environments, not something you self-host on a homelab to learn from or demo in an interview.

### 3.2 The gap Warden fills

| Dimension | Gordon | Generic AIOps vendors | Warden |
|---|---|---|---|
| Deployment | Bundled in Docker Desktop | Cloud SaaS, paid | Self-hosted, free, single binary/compose stack |
| Interface | Docker Desktop UI / CLI, single operator | Web dashboard | **MCP server** — any MCP client (Claude Desktop, your own agents, CI) can drive it |
| Scope | Docker workflow debugging (build, run, Dockerfile) | Full cloud incident lifecycle | Root-cause investigation **with formal hypothesis verification**, scoped to what you can actually build and demo |
| Safety model | Human approval per action, resets per session | Varies, often opaque | **Typed tool allowlist + explicit approval gate + immutable audit log**, documented and testable |
| Verification | None formalized — you judge if it worked | Varies | **First-class state**: a fix cannot be marked resolved without a passing verification step |
| Memory | Persistent as of GA (remembers project context) | Vendor-dependent | **Explicit episodic memory store** — past incidents are retrievable evidence for future hypothesis generation, not just vibes |
| Cost | Free with Docker account | Enterprise pricing | $0 — Ollama + open model, SQLite, self-hosted Prometheus/Grafana |

### 3.3 The honest positioning statement (use this in your README and in interviews, near-verbatim)

*"Warden isn't trying to out-build Docker's own Gordon or a funded AIOps company — it's a from-scratch demonstration that the hard, interesting part of 'AI SRE' isn't the prompting, it's the engineering discipline around it: a typed tool layer instead of shell access, a verification step that's structurally mandatory instead of implied, and an MCP-server interface so the agent is a reusable service, not a bespoke chat UI tied to one vendor."*

That sentence, delivered confidently, is worth more in an interview than any amount of "no one has ever built this before" — because it shows you did the competitive research and made deliberate, defensible design choices instead of building in a vacuum.


---

## 4. Complete System Architecture

### 4.1 High-level component diagram

```mermaid
flowchart TB
    subgraph Clients
        MCPClient[MCP Client<br/>Claude Desktop / your own agent]
        HTTPClient[Direct HTTP client<br/>curl / test harness]
    end

    subgraph Warden["Warden Service (FastAPI process)"]
        API[API Layer<br/>FastAPI routers]
        MCPServer[MCP Server Adapter<br/>exposes tools over MCP]
        Orchestrator[Investigation Orchestrator<br/>drives the state machine]
        Planner[Planner Agent]
        Executor[Executor]
        Verifier[Verifier Agent]
        Reporter[Reporter Agent]
        ToolRegistry[Tool Registry<br/>allowlist + schemas]
        Memory[Memory Store]
    end

    subgraph ToolLayer["Tool Layer (sandboxed)"]
        ReadTools[Read Tools<br/>logs, metrics, container state]
        WriteTools[Write Tools<br/>restart, prune, git pull]
    end

    subgraph Target["Target Infrastructure"]
        Docker[Docker Engine]
        Containers[Running Containers]
        Logs[Container Logs]
    end

    subgraph ObservabilityStack["Observability"]
        Prometheus
        Grafana
        Structlog[Structured Logs]
    end

    subgraph Storage
        SQLite[(SQLite<br/>incidents, audit log, memory)]
    end

    MCPClient -->|MCP protocol| MCPServer
    HTTPClient -->|REST| API
    API --> Orchestrator
    MCPServer --> Orchestrator
    Orchestrator --> Planner
    Orchestrator --> Executor
    Orchestrator --> Verifier
    Orchestrator --> Reporter
    Planner -.reads.-> Memory
    Executor --> ToolRegistry
    ToolRegistry --> ReadTools
    ToolRegistry --> WriteTools
    ReadTools --> Docker
    WriteTools -->|requires approval token| Docker
    Docker --> Containers
    Docker --> Logs
    Orchestrator --> SQLite
    Memory --> SQLite
    Warden -.exports metrics.-> Prometheus
    Prometheus --> Grafana
    Warden -.emits.-> Structlog
```

### 4.2 The core insight the diagram should communicate

Notice the **Tool Registry sits between every agent and the real world.** No agent component — Planner, Executor, Verifier, Reporter — ever touches Docker, the filesystem, or a shell directly. They only ever call named, schema-validated functions from the registry. This is the architectural embodiment of Design Principle #1 (Section 1.3), and it's the single diagram detail worth walking an interviewer through slowly if they ask "so how does the agent actually take action."

### 4.3 Request lifecycle (sequence diagram)

```mermaid
sequenceDiagram
    participant U as User / MCP Client
    participant O as Orchestrator
    participant P as Planner
    participant E as Executor
    participant TR as Tool Registry
    participant V as Verifier
    participant R as Reporter
    participant DB as SQLite

    U->>O: goal: "my backend is failing"
    O->>DB: create incident (state=RECEIVED)
    O->>P: plan_investigation(goal, memory_context)
    P->>DB: query similar past incidents
    P-->>O: InvestigationPlan (ordered read-tool calls)
    O->>DB: state=INVESTIGATING
    loop until hypothesis confident or plan exhausted
        O->>E: execute_next_step(plan)
        E->>TR: validate + run READ tool
        TR-->>E: tool result
        E->>DB: log tool call (audit)
        E-->>O: observation
        O->>P: refine_hypothesis(observations)
        P-->>O: updated hypothesis + confidence
    end
    O->>DB: state=AWAITING_APPROVAL
    O-->>U: proposed fix + blast radius + confidence
    U-->>O: approve (or reject)
    alt approved
        O->>DB: state=EXECUTING_FIX
        O->>E: execute WRITE tool
        E->>TR: validate approval token + run WRITE tool
        TR-->>E: result
        O->>DB: state=VERIFYING
        O->>V: verify(expected_outcome)
        V->>TR: run READ tools again
        V-->>O: pass / fail + evidence
        alt verification fails
            O->>DB: state=INVESTIGATING (loop back)
        else verification passes
            O->>DB: state=RESOLVED
            O->>R: generate_report(full trace)
            R-->>DB: store incident report
            O-->>U: resolved + report link
        end
    else rejected
        O->>DB: state=CLOSED_NO_ACTION
        O-->>U: acknowledged, no action taken
    end
```

### 4.4 Why this sequence diagram matters more than the component diagram

Anyone can draw boxes and arrows. What signals engineering maturity is the **loop-back edge**: verification failing sends the system back to `INVESTIGATING`, not to a dead end or a silent success. That single edge is the entire "verification is mandatory" principle made executable, and it's worth explicitly pointing at in a demo.


---

## 5. Every Service, Explained

Warden runs as a small number of processes, deliberately minimal — this is a portfolio project, not a microservices showcase, and unnecessary service sprawl would actively hurt the "clean system design" signal.

### 5.1 `warden-api` (FastAPI app, the only externally-facing service)
Hosts both the REST API (Section 7) and the MCP server adapter (Section 9) in the same process — they're two transports over the same orchestrator, not two separate systems. Owns request validation, auth (even if trivial for a homelab tool, model it properly — see Section 17), and rate limiting on write-triggering endpoints.

### 5.2 `warden-worker` (async task runner, in-process for v1)
Investigations are long-running (multiple tool calls, LLM round-trips, possibly a human approval wait). For v1, run this as background `asyncio` tasks inside the same process as the API, coordinated through an in-memory + SQLite-backed queue. This is a deliberate scope decision — see Section 24 for the v2 plan to split this into a real Redis-backed worker pool when you want to demonstrate horizontal scaling.

### 5.3 The Tool Layer (not a separate process — a strict module boundary)
Every tool (Section 10) lives behind one interface: `async def run(params: ToolInput) -> ToolResult`. Read tools talk to the Docker SDK and `docker logs`/stats APIs directly. Write tools go through the same interface but are wrapped by an approval-gate decorator that refuses to execute without a valid, single-use approval token issued by the orchestrator.

### 5.4 Target infrastructure (a toy microservice stack you build and intentionally break)
A small Docker Compose stack (3–5 services: a backend API, a worker, Postgres, Redis, maybe an Nginx proxy) that exists purely to be investigated and healed. This is your demo environment — see Section 18 for the failure-injection plan that turns it into a repeatable test harness rather than "I broke it once by hand for the recording."

### 5.5 Observability stack (Prometheus + Grafana, self-hosted via Compose)
Prometheus scrapes both Warden's own metrics (investigation count, tool-call latency, LLM token usage) and the target infrastructure's metrics (via cAdvisor/node-exporter). Grafana visualizes both — one dashboard for "is Warden healthy," one for "is the target infra healthy." Keeping these separate is a deliberate design choice worth mentioning: your monitoring tool should never be a blind spot in its own dashboards.

### 5.6 SQLite (not a separate service — an embedded, file-backed store)
Holds incidents, the full audit log, and the memory store. SQLite is the correct choice here, not a compromise — this is single-node, low-write-volume, and the goal is zero operational overhead. Document explicitly in the bible *why* you didn't reach for Postgres (see Section 13.1) so it reads as a decision, not a shortcut.

---

## 6. Complete Folder Structure

```
warden/
├── app/
│   ├── __init__.py
│   ├── main.py                      # FastAPI app factory, startup/shutdown hooks
│   ├── config.py                    # Pydantic Settings, env-driven config
│   ├── api/
│   │   ├── __init__.py
│   │   ├── router.py                 # top-level API router
│   │   ├── incidents.py              # POST /incidents, GET /incidents/{id}
│   │   ├── approvals.py              # POST /incidents/{id}/approve
│   │   └── health.py                 # /healthz, /readyz
│   ├── mcp/
│   │   ├── __init__.py
│   │   ├── server.py                 # MCP server adapter, tool exposure
│   │   └── schemas.py                # MCP-facing tool schemas
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── planner/
│   │   │   ├── __init__.py
│   │   │   ├── planner.py            # PydanticAI planner agent
│   │   │   └── prompts.py
│   │   ├── verifier/
│   │   │   ├── __init__.py
│   │   │   ├── verifier.py
│   │   │   └── prompts.py
│   │   └── reporter/
│   │       ├── __init__.py
│   │       ├── reporter.py
│   │       └── prompts.py
│   ├── orchestrator/
│   │   ├── __init__.py
│   │   ├── orchestrator.py           # drives the state machine end to end
│   │   ├── state_machine.py          # explicit states + transitions
│   │   └── executor.py               # calls tools, records audit trail
│   ├── tools/
│   │   ├── __init__.py
│   │   ├── base.py                   # ToolInput/ToolResult, base tool interface
│   │   ├── registry.py                # allowlist, schema registration
│   │   ├── read/
│   │   │   ├── containers.py
│   │   │   ├── logs.py
│   │   │   ├── metrics.py
│   │   │   └── health.py
│   │   └── write/
│   │       ├── restart.py
│   │       ├── prune.py
│   │       └── git_pull.py
│   ├── memory/
│   │   ├── __init__.py
│   │   ├── store.py                   # save/retrieve past incidents
│   │   └── retrieval.py               # similarity search over past incidents
│   ├── db/
│   │   ├── __init__.py
│   │   ├── models.py                  # SQLModel/SQLAlchemy models
│   │   ├── session.py
│   │   └── migrations/                # Alembic
│   ├── observability/
│   │   ├── __init__.py
│   │   ├── logging.py                 # structlog config
│   │   └── metrics.py                 # Prometheus client instrumentation
│   └── security/
│       ├── __init__.py
│       ├── approval.py                # approval-token issuance/validation
│       └── auth.py
├── tests/
│   ├── unit/
│   ├── integration/                    # spins up Docker Compose target stack
│   ├── failure_injection/              # chaos scenarios, see Section 18
│   └── e2e/
├── infra/
│   ├── docker-compose.yml              # Warden + Prometheus + Grafana
│   ├── docker-compose.target.yml       # the toy stack Warden investigates
│   ├── Dockerfile
│   ├── prometheus.yml
│   └── grafana/
│       └── dashboards/
├── docs/
│   ├── PROJECT_BIBLE.md                # this document
│   ├── adr/                            # Architecture Decision Records
│   ├── demo_script.md
│   └── diagrams/
├── scripts/
│   ├── seed_target_stack.sh
│   └── inject_failure.sh
├── .github/
│   └── workflows/
│       ├── ci.yml
│       └── failure-injection.yml
├── pyproject.toml
├── README.md
└── .env.example
```


---

## 7. API Design

REST is the transport for humans/tests; MCP (Section 9) is the transport for agents. Both call the same orchestrator — keep the API layer thin.

### 7.1 Endpoints

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/incidents` | Start an investigation. Body: `{"goal": "my backend is failing", "context": {...}}` |
| `GET` | `/incidents/{id}` | Full incident state: current phase, hypothesis history, tool-call log |
| `GET` | `/incidents/{id}/stream` | Server-Sent Events stream of incident progress (nice demo feature) |
| `POST` | `/incidents/{id}/approve` | Approve a proposed write action. Body: `{"approval_token": "...", "decision": "approve"|"reject"}` |
| `GET` | `/incidents` | List incidents, filterable by state/date |
| `GET` | `/incidents/{id}/report` | Final Markdown/JSON postmortem |
| `GET` | `/tools` | Introspect the tool registry (name, schema, read/write, description) |
| `GET` | `/healthz` / `/readyz` | Liveness/readiness |
| `GET` | `/metrics` | Prometheus scrape endpoint |

### 7.2 Example: starting an incident

```http
POST /incidents
Content-Type: application/json

{
  "goal": "my backend is failing",
  "context": {"service_hint": "backend-api"}
}
```

```json
{
  "incident_id": "inc_7f3a2c",
  "state": "RECEIVED",
  "created_at": "2026-07-03T10:15:00Z"
}
```

### 7.3 Example: the approval gate response shape

```json
{
  "incident_id": "inc_7f3a2c",
  "state": "AWAITING_APPROVAL",
  "hypothesis": {
    "summary": "backend-api container OOM-killed at 10:12:41 after a memory leak in the /export endpoint under load",
    "confidence": 0.82,
    "evidence": ["tool_call_14", "tool_call_17", "tool_call_19"]
  },
  "proposed_action": {
    "tool": "restart_container",
    "params": {"container": "backend-api"},
    "blast_radius": "single container restart, ~3s downtime, no data loss expected",
    "approval_token": "apr_9c1e..."
  }
}
```

Every field in `proposed_action` is deliberately explicit — a reviewer skimming this JSON should immediately understand that Warden is not silently taking destructive action.

### 7.4 Design conventions
All endpoints return Pydantic-validated response models (OpenAPI docs are free from FastAPI — link them in your README). Errors follow a single `ProblemDetail` shape (RFC 7807-ish) rather than ad hoc error bodies. Every mutating endpoint requires an `Idempotency-Key` header, because agent clients retry.

---

## 8. Agent Architecture

Four distinct agent roles. Each is a separate PydanticAI agent with its own system prompt, its own structured output schema, and — critically — its own narrow slice of context. Do not build one mega-agent with a giant prompt; the separation is itself the design signal.

### 8.1 Planner
**Input:** the user's goal, relevant memory (Section 11), the current set of observations gathered so far.
**Output (structured):** `InvestigationPlan` — an ordered list of read-tool calls with a stated rationale per step, plus a running `Hypothesis` object (`summary: str`, `confidence: float`, `supporting_evidence: list[str]`, `contradicting_evidence: list[str]`).
**Responsibility boundary:** the Planner never calls a tool itself. It only ever emits a plan; the Orchestrator/Executor is what actually invokes tools. This separation means the Planner's output is always inspectable and replayable independent of execution — a good testing property to call out.

### 8.2 Executor (not an LLM agent — deliberately deterministic)
Takes a single step from the Planner's plan, validates it against the Tool Registry schema, executes it, and records the raw result plus a structured audit-log row. The Executor is boring on purpose: it's the part of the system where you want zero creativity and maximum predictability.

### 8.3 Verifier
**Input:** the fix that was executed, and an explicit `expected_outcome` the Planner had to state *before* the fix was approved (this ordering is important — you never let the system define "success" after the fact, only before, to avoid retroactive goalpost-moving).
**Output (structured):** `VerificationResult` — `passed: bool`, `evidence: list[str]`, `explanation: str`. The Verifier is only allowed to call read tools; it re-gathers fresh evidence, it does not simply trust the Executor's "exit code 0."

### 8.4 Reporter
**Input:** the complete incident trace (every tool call, every hypothesis revision, the final verification).
**Output:** a structured incident report (JSON) plus a rendered Markdown postmortem, written to require zero editing before being shown to a human — timeline, root cause, evidence citations per claim, action taken, verification result, and a "what would have caught this sooner" section.
**Anti-hallucination constraint:** the Reporter's system prompt explicitly forbids stating anything not traceable to a specific `tool_call_id` in the trace, and the output schema requires an evidence-ID citation on every factual claim in the timeline. This is the same grounding discipline used in Contract Guardian/Quorum from the earlier ideation doc — carry it through here too.

### 8.5 Orchestrator (glue, not an agent)
A plain Python state machine (Section 12) that calls Planner → Executor (loop) → Verifier → Reporter in sequence, persisting state to SQLite after every transition so an investigation can survive a process restart mid-flight — a good thing to explicitly test (Section 19).


---

## 9. MCP Integration Strategy

This is the section that differentiates Warden from "yet another AI SRE demo" — Warden is exposed *as* an MCP server, not built on top of one third-party MCP client.

### 9.1 Two roles, don't conflate them
- **Warden-as-MCP-server:** Warden's own capabilities (`start_investigation`, `get_incident_status`, `approve_action`, `list_tools`) are exposed as MCP tools, so any MCP client (Claude Desktop, a CI pipeline, a future agent you build) can drive an investigation without touching Warden's REST API directly.
- **Warden-as-MCP-client (optional, v2):** Warden's own internal tool layer *could* eventually delegate to external MCP servers (e.g., Docker's own MCP Toolkit servers) instead of hand-rolling every tool. For v1, keep the tool layer native/hand-rolled (Section 10) — it's more auditable and it's the part you actually want to demonstrate you can build correctly. Note this v1/v2 boundary explicitly in your README so it reads as a scoping decision, not an oversight.

### 9.2 Why exposing Warden as an MCP server (not just a REST API) is the right call
An MCP server is a much stronger portfolio signal than a REST API alone right now, precisely because it's new enough that a properly safety-engineered one is rare (see Project #16, MCP Homelab Ops Copilot, in the earlier ideation doc — this *is* that project, deepened). It also makes a genuinely better demo: "watch me ask Claude Desktop to investigate my broken backend, and watch Claude call into Warden's tools with a human-approval gate in between" is a much more compelling five-minute video than a Postman collection.

### 9.3 MCP tool surface (what gets exposed)

```python
# app/mcp/server.py (sketch)
from mcp.server import Server
import mcp.types as types

server = Server("warden")

@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="start_investigation",
            description="Start an autonomous SRE investigation for a stated problem.",
            inputSchema={
                "type": "object",
                "properties": {
                    "goal": {"type": "string"},
                    "context": {"type": "object"}
                },
                "required": ["goal"]
            }
        ),
        types.Tool(
            name="get_incident_status",
            description="Get the current state, hypothesis, and evidence for an incident.",
            inputSchema={"type": "object", "properties": {"incident_id": {"type": "string"}}, "required": ["incident_id"]}
        ),
        types.Tool(
            name="approve_action",
            description="Approve or reject a proposed write action for an incident awaiting approval.",
            inputSchema={
                "type": "object",
                "properties": {
                    "incident_id": {"type": "string"},
                    "approval_token": {"type": "string"},
                    "decision": {"type": "string", "enum": ["approve", "reject"]}
                },
                "required": ["incident_id", "approval_token", "decision"]
            }
        ),
    ]

@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    # dispatches to the SAME orchestrator used by the REST API — one source of truth
    ...
```

**Critical design point:** notice `start_investigation` is exposed at MCP level, but the *individual* read/write infrastructure tools (`restart_container`, `docker_prune`, etc.) are deliberately **not** exposed directly over MCP in v1. An external MCP client can ask Warden to investigate and can approve/reject Warden's proposed actions — it cannot bypass Warden's own planner/verifier loop and call `restart_container` directly. This is a security boundary worth stating explicitly in the doc and defending in an interview: the MCP surface should expose *capabilities*, not raw infrastructure access.

### 9.4 Transport
Start with stdio transport (simplest, works directly with Claude Desktop's local MCP config) for v1; add SSE/HTTP transport in v2 once you want Warden reachable from a remote client, which also gives you a natural excuse to discuss authentication over MCP (a genuinely current, unsettled area worth having an opinion on in interviews).

---

## 10. Tool Registry Design

### 10.1 The core abstraction

```python
# app/tools/base.py
from pydantic import BaseModel
from enum import Enum

class ToolKind(str, Enum):
    READ = "read"
    WRITE = "write"

class ToolResult(BaseModel):
    success: bool
    data: dict
    error: str | None = None
    duration_ms: int

class ToolSpec(BaseModel):
    name: str
    kind: ToolKind
    description: str
    input_schema: type[BaseModel]
    requires_approval: bool          # always True for WRITE, always False for READ — enforced, not configurable per-instance
    timeout_seconds: int = 10
    max_calls_per_incident: int = 20  # loop/runaway protection
```

### 10.2 The registry itself is an allowlist, not a plugin system
Tools are registered explicitly at startup from a fixed module list — there is no dynamic tool loading, no "the agent can register new tools," no eval of agent-provided code. This is a deliberate, named constraint (Design Principle #1) and should be stated as such in the bible and the README: **the attack surface is the union of hand-written tool functions, full stop.**

### 10.3 v1 tool catalog

**Read tools** (autonomous, no approval):
- `list_containers` — status, health, restart count per container
- `get_container_logs` — tail N lines or time-windowed, with optional grep pattern
- `get_container_stats` — CPU/mem/network from Docker stats API
- `get_recent_deploys` — git log / image digest history for a service
- `check_dependency_health` — HTTP health-check calls to declared service dependencies
- `get_disk_usage` — host + volume disk pressure

**Write tools** (require approval token):
- `restart_container` — targeted restart of one container
- `restart_service` — Compose-level service restart (may restart multiple containers)
- `docker_prune` — reclaim disk space (images/volumes/build cache), scoped flags only, never `--all` blindly
- `git_pull` — pull latest on a target repo path, only if working tree is clean (checked first)

### 10.4 The approval-gate decorator (the actual safety mechanism)

```python
# app/security/approval.py
def requires_approval(tool_fn):
    async def wrapper(params, approval_token: str | None = None):
        if not approval_token or not await validate_and_consume_token(approval_token, tool=tool_fn.__name__, params=params):
            raise ApprovalRequiredError(tool=tool_fn.__name__, params=params)
        return await tool_fn(params)
    return wrapper
```

Tokens are single-use, scoped to the exact tool name + parameter hash they were issued for (so approving "restart backend-api" can't be replayed to approve "restart postgres"), and expire after a short TTL. This is a good, concrete answer to "how do you prevent an agent from doing something destructive" in an interview — you're not trusting the LLM to behave, you're making misuse structurally impossible at the token layer.


---

## 11. Memory System

### 11.1 What "memory" means here (and what it deliberately doesn't)
Memory in Warden is **episodic incident memory**, not a general-purpose personal knowledge base — don't let this drift into becoming a RAG-your-notes project. Every resolved (or closed) incident is stored with its goal, hypothesis history, root cause, and outcome; future investigations retrieve semantically similar past incidents as *precedent evidence* the Planner can use, exactly the same "grounded retrieval, not generic RAG" pattern used well in Chaos Sentinel and The Understudy from the earlier ideation doc.

### 11.2 Storage
`pgvector` would be the "correct" answer at scale, but for v1, given the free/local-first constraint and modest incident volume, store embeddings directly in SQLite as BLOBs and do cosine similarity in Python (`numpy`) at query time. This is fast enough at hundreds-to-low-thousands of incidents and avoids an extra service. Document this as an explicit, justified tradeoff (Section 13.1) rather than silently under-building.

### 11.3 Retrieval flow
```python
# app/memory/retrieval.py (sketch)
async def retrieve_similar_incidents(goal: str, k: int = 3) -> list[IncidentMemory]:
    query_embedding = await embed(goal)   # local embedding model, sentence-transformers
    candidates = await db.get_all_incident_embeddings()
    scored = [(cosine_similarity(query_embedding, c.embedding), c) for c in candidates]
    scored.sort(reverse=True, key=lambda x: x[0])
    return [c for score, c in scored[:k] if score > SIMILARITY_THRESHOLD]
```

### 11.4 What gets fed to the Planner
Not raw past transcripts (too noisy, invites the Planner to anchor on irrelevant detail) — a compact `IncidentSummary`: goal, root cause, fix applied, whether verification passed, and a link to the full report if it wants to dig deeper via a tool call. This keeps context usage bounded and is a good "how do you manage context window growth" answer.

---

## 12. State Machine

### 12.1 States

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> INVESTIGATING
    INVESTIGATING --> INVESTIGATING: refine hypothesis
    INVESTIGATING --> AWAITING_APPROVAL: confident fix proposed
    INVESTIGATING --> ESCALATED: confidence too low / plan exhausted
    AWAITING_APPROVAL --> EXECUTING_FIX: approved
    AWAITING_APPROVAL --> CLOSED_NO_ACTION: rejected
    AWAITING_APPROVAL --> EXPIRED: approval timeout
    EXECUTING_FIX --> VERIFYING
    VERIFYING --> RESOLVED: verification passed
    VERIFYING --> INVESTIGATING: verification failed, loop back
    VERIFYING --> ESCALATED: max fix attempts exceeded
    RESOLVED --> [*]
    ESCALATED --> [*]
    CLOSED_NO_ACTION --> [*]
    EXPIRED --> [*]
```

### 12.2 Why `ESCALATED` is a first-class terminal state, not a failure mode
A production-minded agent has to know when to stop and hand off to a human — an agent that either loops forever or confidently proposes a bad fix under low confidence is worse than one that says "I've investigated, here's what I found, I'm not confident enough to propose a fix, here's a human-readable summary of my investigation so far." Modeling `ESCALATED` as an equally-valid terminal state (with its own Reporter output) is a strong, explicit answer to "how do you handle agent uncertainty" in an interview — treat it as a feature you'll demo, not an edge case you'll patch around.

### 12.3 Implementation notes
Implement as an explicit `Enum` + a `TRANSITIONS: dict[State, set[State]]` table that the Orchestrator checks before every transition — an illegal transition should raise, not silently happen. Persist `(incident_id, state, transitioned_at, reason)` as an append-only table (Section 13) so the full state history is itself part of the audit trail, and so a crashed process can resume by reading the last known state on restart.

---

## 13. Database Schema

### 13.1 Why SQLite, stated explicitly (don't let a reviewer wonder if this was a shortcut)
Single-node deployment, low write volume (investigations are not high-frequency events), zero operational overhead, and it's trivial to ship the whole database as one file for a demo/interview walkthrough ("here's the actual SQLite file from a real investigation I ran last night"). The schema below is written to be Postgres-portable (no SQLite-only features relied upon) — noting that portability is itself the mitigation for "what if this needs to scale," which is a better answer than switching databases preemptively.

### 13.2 Schema

```sql
CREATE TABLE incidents (
    id              TEXT PRIMARY KEY,           -- e.g. inc_7f3a2c
    goal            TEXT NOT NULL,
    context_json    TEXT,                       -- arbitrary caller-supplied context
    state           TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    resolved_at     TEXT
);

CREATE TABLE state_transitions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id     TEXT NOT NULL REFERENCES incidents(id),
    from_state      TEXT,
    to_state        TEXT NOT NULL,
    reason          TEXT,
    transitioned_at TEXT NOT NULL
);

CREATE TABLE hypotheses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id     TEXT NOT NULL REFERENCES incidents(id),
    summary         TEXT NOT NULL,
    confidence      REAL NOT NULL,
    supporting_evidence_json    TEXT,
    contradicting_evidence_json TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE tool_calls (                        -- the audit log — append-only, never updated
    id              TEXT PRIMARY KEY,             -- e.g. tool_call_14
    incident_id     TEXT NOT NULL REFERENCES incidents(id),
    tool_name       TEXT NOT NULL,
    kind            TEXT NOT NULL,                -- read | write
    params_json     TEXT NOT NULL,
    result_json     TEXT,
    success         INTEGER NOT NULL,
    approval_token  TEXT,                         -- null for read tools
    started_at      TEXT NOT NULL,
    duration_ms     INTEGER
);

CREATE TABLE approvals (
    token           TEXT PRIMARY KEY,
    incident_id     TEXT NOT NULL REFERENCES incidents(id),
    tool_name       TEXT NOT NULL,
    params_hash     TEXT NOT NULL,
    decision        TEXT,                          -- null until decided
    issued_at       TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    decided_at      TEXT
);

CREATE TABLE reports (
    incident_id     TEXT PRIMARY KEY REFERENCES incidents(id),
    markdown        TEXT NOT NULL,
    json_summary    TEXT NOT NULL,
    generated_at    TEXT NOT NULL
);

CREATE TABLE incident_memory (
    incident_id     TEXT PRIMARY KEY REFERENCES incidents(id),
    embedding       BLOB NOT NULL,                 -- float32 vector, serialized
    embedding_model TEXT NOT NULL,
    summary         TEXT NOT NULL
);
```

Note `tool_calls` and `state_transitions` are explicitly append-only in application logic (no `UPDATE`/`DELETE` code paths at all — enforce this with a DB trigger if you want the extra rigor point) — this is the same "immutable audit trail" pattern as Quorum from the earlier ideation doc, and it's worth naming explicitly as a deliberate cross-project design pattern if asked.


---

## 14. Docker Architecture

### 14.1 Two separate Compose stacks — never conflate them
- **`infra/docker-compose.yml`** — Warden itself: the FastAPI app, Prometheus, Grafana. This is "the tool."
- **`infra/docker-compose.target.yml`** — the toy microservice stack Warden investigates (backend API, worker, Postgres, Redis, Nginx). This is "the patient."

Keeping these as two separate Compose files (on two separate Docker networks, bridged only through the Docker socket that Warden reads) is itself a security-relevant design decision: Warden's own containers should never be reachable as *targets* of Warden's write tools. State this constraint explicitly in a config allowlist (`WARDEN_MANAGED_CONTAINER_PREFIX=target_`) so it's enforced in code, not just by convention.

### 14.2 How Warden reaches Docker
Mount the Docker socket read-write into Warden's container (`/var/run/docker.sock`) — and immediately flag this as the single biggest deliberate risk in the whole system in your Security Model section (14.3/17) rather than hoping nobody notices. Socket access is effectively root-on-host; the mitigations are: (a) Warden never runs arbitrary commands through the socket, only the fixed, narrow Docker SDK calls behind the tool registry, (b) the container-prefix allowlist above, (c) running Warden itself as a non-root user inside its own container, (d) documenting this as a known homelab-scope tradeoff that would need to change (e.g., a privilege-separated Docker-proxy sidecar with its own ACL) before ever touching real production infrastructure.

### 14.3 Dockerfile approach
Multi-stage build: a `builder` stage installing dependencies with `uv`/`pip` into a venv, copied into a slim `python:3.12-slim` runtime stage. Non-root `USER warden`. Healthcheck hitting `/healthz`. Pin all base image digests, not just tags, and run Docker Scout (free, built into Docker Desktop/Hub) as a CI step — genuinely free supply-chain hygiene worth having in your CI badge.

---

## 15. Logging Strategy

### 15.1 structlog, everywhere, structured from day one
Every log line is a structured event, not a formatted string — `logger.info("tool_call.completed", tool=name, incident_id=iid, duration_ms=42, success=True)`, never `logger.info(f"Tool {name} finished in 42ms")`. This is explicitly called out as a named pitfall in your own uploaded plan ("Unstructured logging") — treat it as non-negotiable from the first commit, because retrofitting structured logging later is exactly the kind of thing that never actually happens.

### 15.2 Correlation
Every log line inside an incident's lifecycle carries `incident_id` (and `tool_call_id` where applicable) via `structlog.contextvars` bound at the top of the request/task, so you can `grep incident_id=inc_7f3a2c` across the whole log stream and get the complete story — a good thing to literally demo ("watch me debug Warden itself using its own logs").

### 15.3 Output
JSON in production/Docker (machine-parseable, ready for Loki if you extend observability later), pretty console rendering in local dev (`structlog.dev.ConsoleRenderer`) — configured by environment, not by hand-editing code.

---

## 16. Observability

### 16.1 Metrics Warden exports (Prometheus)
- `warden_incidents_total{state=...}` — counter, labeled by terminal state
- `warden_investigation_duration_seconds` — histogram, RECEIVED → terminal
- `warden_tool_call_duration_seconds{tool=..., kind=...}` — histogram per tool
- `warden_tool_call_failures_total{tool=...}` — counter
- `warden_llm_tokens_total{agent=..., direction=in|out}` — counter, cost/usage visibility
- `warden_verification_pass_rate` — gauge, rolling — arguably the single most important number in the whole system, since it's the direct measure of "is this agent actually trustworthy"

### 16.2 Grafana dashboards
- **Warden Health** — request rate, error rate, LLM latency, active incidents, verification pass rate over time
- **Target Infra Health** — the toy stack's own container CPU/mem/restarts (via cAdvisor), useful both as ground truth to sanity-check Warden's diagnoses against and as a nice "before/after" panel during a failure-injection demo

### 16.3 Tracing (stretch, v2)
OpenTelemetry spans across Planner → Executor → tool call → Verifier, exported to a free local Jaeger/Grafana Tempo instance. Not required for v1, but the state-machine design (Section 12) already gives you natural span boundaries for free if you add this later — worth a one-line ADR noting the seam is intentionally left open.

---

## 17. Security Model

### 17.1 Threat model, stated explicitly
Primary threats, in priority order: (1) the LLM proposing or being tricked into a destructive action outside its intended scope, (2) a compromised/malicious tool input causing unintended blast radius, (3) an unauthorized caller reaching Warden's API/MCP surface and triggering investigations or approvals they shouldn't be able to. Notably, this is directly informed by the real February 2026 Ask Gordon prompt-injection CVE (Section 3.1) — cite it explicitly in your security doc as prior art for why this threat model isn't hypothetical.

### 17.2 Mitigations, mapped to threats
1. **Typed tool allowlist + approval-gate tokens** (Sections 10.4, 12) — no destructive action executes without a token scoped to the exact tool+params it was issued for.
2. **Container-prefix allowlist** (Section 14.1) — Warden can never target its own infrastructure or anything outside the declared `target_` namespace, enforced at the tool layer, not just by human discipline.
3. **Auth on the API/MCP surface** — even for a homelab tool, implement a real (if simple) bearer-token auth on every mutating endpoint, and note in the bible that a from-scratch project skipping auth "because it's just for me" is a common, easily-avoided portfolio red flag.
4. **Prompt-injection awareness in tool outputs** — log output from `get_container_logs` is untrusted input (a malicious/crafted log line could attempt to inject instructions into the Planner's next turn). Mitigation: read-tool outputs are wrapped in an explicit `<tool_output>` boundary in the prompt template with an explicit system-prompt instruction that content inside it is data, never instructions — and, as defense in depth, the write-tool approval gate means even a successfully-injected plan still can't execute a destructive action without a human clicking approve.
5. **Rate limits / max-calls-per-incident** (Section 10.1) — bounds runaway tool-call loops regardless of cause.

### 17.3 What's explicitly out of scope for v1 (say so, don't hide it)
Multi-tenant isolation, network-level segmentation beyond Docker's own bridge networks, and secrets management beyond `.env` + `.gitignore` are all out of scope for a homelab-scale v1. Naming these explicitly as deliberate scope cuts (with a one-line "what would need to change for production" note each) reads as far more senior than pretending they don't exist.

---

## 18. Failure Injection Plan

### 18.1 Why this section matters more than it looks like it should
A demo where you manually broke something once, off-camera, is not credible. A **repeatable, scripted failure-injection harness** that your test suite and your demo both call into is credible, reusable, and doubles as your integration test fixture — this is the same idea as Chaos Sentinel from the earlier ideation doc, scoped down to exactly what Warden needs.

### 18.2 Injected failure scenarios (`scripts/inject_failure.sh`, parameterized)
1. **OOM kill** — a container with a tight memory limit running a script that leaks memory until killed
2. **Dependency outage** — stop the Postgres/Redis container the backend depends on, backend starts erroring
3. **Bad deploy** — `git checkout` a deliberately broken commit in the target repo and restart the service
4. **Disk pressure** — fill a bind-mounted volume until writes fail
5. **Slow death** — a container that responds to health checks but degrades latency over time (tests whether Warden's read tools catch gradual degradation, not just hard crashes)

### 18.3 Harness design
Each scenario is a small Python class implementing `inject() -> None` and `expected_root_cause: str`, registered in a table your integration tests iterate over: spin up the target stack fresh, inject scenario N, invoke Warden with a generic goal ("something's wrong with my backend"), assert the final hypothesis's root cause matches (via embedding similarity, not exact string match — root-cause phrasing will legitimately vary run to run) the scenario's `expected_root_cause`, and assert verification passed. This single harness is simultaneously your chaos-engineering demo, your integration test suite, and your CI gate (Section 21) — good return on one piece of infrastructure.


---

## 19. Testing Strategy

### 19.1 Layers
- **Unit** — pure logic: state machine transition rules, approval-token validation, memory similarity scoring, Pydantic schema validation. No Docker, no LLM, fast, run on every save.
- **Integration** — real Docker Compose target stack, real SQLite, but the LLM calls go through a **recorded-response fixture layer** (store real Ollama/Qwen responses once, replay them deterministically in CI) so tests aren't flaky or slow because of model variance. This is a genuinely important design point to call out: non-deterministic LLM output and deterministic CI are in tension, and a response-fixture/replay layer is the honest engineering answer, not "just run it and hope."
- **Failure injection** — the Section 18 harness, run against a live Ollama instance (not fixtures) at least in a nightly/manual CI job, since the whole point is testing real model reasoning against real injected failures end to end.
- **E2E** — full MCP round-trip: a test MCP client calls `start_investigation`, polls `get_incident_status`, calls `approve_action`, asserts `RESOLVED`.

### 19.2 What "process restart mid-investigation" tests look like
Deliberately kill the Warden process while an incident is in `INVESTIGATING`, restart it, assert it resumes from the last persisted state rather than losing the incident — a direct test of the "persist state after every transition" claim in Section 12.3, and a great thing to show working live in a demo.

### 19.3 Coverage expectations
Don't chase a coverage number for its own sake — but the Tool Registry, State Machine, and Approval Gate modules (the actual safety-critical code) should be at or near 100%, explicitly, because that's the part of the system where a bug is a real-world safety issue, not just a bad test grade.

---

## 20. Coding Conventions

- **Python 3.12**, full type hints everywhere, `mypy --strict` in CI (or `pyright` if preferred — pick one, don't run both).
- **Pydantic v2** for every data boundary — API request/response, tool inputs/outputs, agent structured outputs. If it crosses a function boundary that matters, it's a Pydantic model, not a dict.
- **`ruff`** for linting + formatting (fast, replaces black+isort+flake8 in one tool — worth a one-line note in the README about why, it's a small but real signal of staying current).
- **Async by default** for anything doing I/O (Docker SDK calls, DB queries, LLM calls) — but don't cargo-cult `async def` onto pure functions that do no I/O; be able to explain the distinction if asked.
- **No bare `except:`**, ever — catch specific exceptions, and every caught exception at a system boundary gets logged with `structlog` before being translated into a typed error response.
- **Docstrings on every public function** in `agents/`, `tools/`, and `orchestrator/` — these modules are the ones a reviewer (or an interviewer reading your code live) will open first.
- **One module, one responsibility** — if `orchestrator.py` starts importing Docker SDK calls directly instead of going through `tools/`, that's a boundary violation worth stopping and fixing immediately, not a "clean up later."

---

## 21. Git Workflow

- **Trunk-based with short-lived feature branches** — `feat/planner-agent`, `feat/approval-gate`, `fix/state-machine-race`. No long-lived `develop` branch for a solo project; it adds process overhead without the multi-contributor benefit it exists for.
- **Conventional Commits** (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`) — enables an auto-generated changelog, and is a small, free "this person works the way real teams work" signal.
- **PRs even solo** — open a PR from your feature branch into `main` for every phase in the roadmap (Section 22), let CI run, self-review the diff, then merge. This gives you a clean, readable history of engineering decisions (and, not incidentally, a very natural place to link back to this project bible's ADRs when a decision changes mid-build).
- **ADRs (`docs/adr/`)** — every non-trivial decision (SQLite over Postgres, in-process async over Redis/Celery for v1, stdio over SSE MCP transport for v1) gets a short numbered Architecture Decision Record: context, decision, consequences. This is the single highest-leverage documentation habit in this whole plan — it's what turns "I made some choices" into "I can defend every choice I made," which is exactly what a senior interviewer probes for.
- **Tags** at the end of each roadmap phase (`v0.1-planner`, `v0.2-verifier`, ...) so you (and anyone reviewing the repo) can literally check out the state of the project at any milestone.


---

## 22. Development Roadmap (Week-by-Week)

Scoped for **10–12 weeks at a part-time, evenings/weekends pace** — adjust down if you can go full-time on it, but resist the urge to compress the ordering; each phase deliberately de-risks the next.

**Week 1 — Foundations, no AI yet.** Repo scaffold, folder structure (Section 6), FastAPI skeleton, SQLite schema + migrations, structured logging wired up, `docker-compose.target.yml` toy stack running and reachable. *Milestone: `docker compose up` gives you a working, boring, non-AI system with health checks and logs.*

**Week 2 — Tool Registry + read tools.** Implement the base `Tool`/`ToolResult` interface, the allowlist registry, and all read tools (`list_containers`, `get_container_logs`, `get_container_stats`, `check_dependency_health`). Unit + integration tests. *Milestone: you can call `list_containers` via a raw script and get real Docker data back, fully audited to SQLite, zero LLM involved.*

**Week 3 — State machine + Orchestrator skeleton.** Implement Section 12's state machine, persistence-after-every-transition, and a manually-driven Orchestrator (no Planner yet — you manually specify which tool to call next via a test harness). *Milestone: you can drive a fake incident through every state by hand and see it survive a process restart.*

**Week 4 — Planner agent.** PydanticAI planner, structured `InvestigationPlan`/`Hypothesis` output, wired to real read tools via the Orchestrator loop. *Milestone: state a real goal, watch the Planner autonomously investigate using only read tools and produce a hypothesis.*

**Week 5 — Approval gate + write tools.** Token issuance/validation, all write tools, the `AWAITING_APPROVAL` → `EXECUTING_FIX` transition. *Milestone: Warden proposes a real fix, you approve it via the API, it actually restarts a container.*

**Week 6 — Verifier agent.** Structured `VerificationResult`, the `VERIFYING` → `RESOLVED`/back-to-`INVESTIGATING` loop. *Milestone: inject a real failure (Week 8's harness, built early/minimally here just for this test), let Warden fix it, and watch it correctly loop back if the first fix doesn't actually resolve things — construct a scenario deliberately where the first fix attempt is insufficient, to prove the loop-back edge really works, not just the happy path.*

**Week 7 — Reporter agent + Memory system.** Grounded, evidence-cited Markdown reports; embedding-based incident memory storage/retrieval; Planner updated to consume memory context. *Milestone: run two similar incidents back to back, see the second investigation visibly reference the first in its plan.*

**Week 8 — Failure injection harness.** Build out all five scenarios (Section 18), wire into integration tests and CI. *Milestone: `pytest tests/failure_injection` runs all five scenarios against a fresh stack and passes unattended.*

**Week 9 — MCP server adapter.** Expose `start_investigation`/`get_incident_status`/`approve_action` over MCP, test with Claude Desktop as a real client. *Milestone: drive a full incident lifecycle from Claude Desktop's chat UI, approving the fix from there.*

**Week 10 — Observability + Security hardening.** Prometheus metrics, Grafana dashboards, the container-prefix allowlist, auth on mutating endpoints, a real security-model pass against Section 17's threat list. *Milestone: a Grafana dashboard you'd be comfortable screen-sharing in an interview.*

**Week 11 — Polish, docs, CI/CD.** README (Section 28), ADRs backfilled/cleaned up, GitHub Actions running the full test suite (including failure injection) on every PR, Docker Scout scan in CI. *Milestone: a stranger can clone the repo and be running a full demo within 15 minutes following only the README.*

**Week 12 — Demo recording + buffer.** Record the demo script (Section 29), fix whatever breaks when you try to record it (something always does), buffer week for anything that slipped. *Milestone: a 3–5 minute demo video linked from your README and resume.*

---

## 23. Production Deployment

Even though "production" here means "your own free-tier VM or homelab box," treat it with real production discipline — that discipline is the actual thing being demonstrated.

- **Target:** a single Oracle Cloud Always-Free VM (ARM, 4 OCPU/24GB is available on the free tier) or your own homelab box, running the full Compose stack (Warden + target stack + Prometheus/Grafana) behind Caddy or Nginx for TLS via a free domain (e.g., DuckDNS + Let's Encrypt).
- **CI/CD:** GitHub Actions runs lint → typecheck → unit → integration → failure-injection on every PR; on merge to `main`, builds and pushes a versioned image to GHCR (free for public repos), and a manual-trigger deploy workflow SSHs in and does a `docker compose pull && up -d` — document this as a deliberate choice vs. auto-deploy-on-merge, since auto-deploying an agent that can restart containers on merge is a legitimately interesting thing to have an opinion about.
- **Backups:** the SQLite file (incidents, audit log, memory) is the only real state — back it up with a scheduled `sqlite3 .backup` to a second volume or free-tier object storage (Cloudflare R2 free tier), not just relying on the VM's disk.
- **Secrets:** `.env` file, never committed (`.gitignore` from commit 1), documented in `.env.example` with every required variable and a one-line description.

---

## 24. Future Roadmap (v2, v3)

**v2 — Scale the worker model.** Replace in-process asyncio task handling with a real Redis + RQ/Celery worker pool, enabling multiple concurrent investigations without head-of-line blocking. Add OpenTelemetry tracing across the agent pipeline. Add SSE/HTTP MCP transport for remote clients. Migrate memory embeddings from in-SQLite cosine search to Qdrant if incident volume genuinely grows past what SQLite handles comfortably.

**v2 — Delegate to external MCP servers.** Instead of only hand-rolled tools, let Warden's tool layer optionally call out to Docker's own MCP Toolkit servers (Section 3) for capabilities you don't want to reimplement (e.g., a GitHub MCP server for richer deploy-history context) — with the same approval-gate discipline applied uniformly regardless of whether a tool is native or delegated.

**v2 — Multi-service correlation.** Extend beyond single-container root-causing to correlate failures across the whole target stack (a lightweight version of "The Alibi Engine" from the earlier ideation doc) — useful, and a natural way to reuse the memory/embedding infrastructure you already built.

**v3 — Kubernetes target support.** Add a `k8s` tool-layer backend alongside the Docker one, behind the same `ToolSpec` interface, to show the abstraction actually holds up outside its original assumption.

**v3 — Multi-agent panel for high-risk fixes** (borrowing the "Quorum" pattern from the earlier ideation doc) — for write actions above a risk threshold, require independent agreement from a small panel of differently-prompted verifier agents before issuing the approval token, with disagreement surfaced rather than resolved by majority vote.


---

## 25. Interview Questions You Should Be Able to Answer

Prepare real, specific answers to these — vague answers here are the fastest way to expose a project as shallower than it looks on paper.

1. "Walk me through what happens, system-by-system, when a user says 'my backend is failing.'" *(You should be able to narrate Section 4.3's sequence diagram from memory, without looking at it.)*
2. "How do you prevent the LLM from taking a destructive action it shouldn't?" *(Approval-gate tokens, Section 10.4 — not 'we tell it to be careful in the prompt.')*
3. "What happens if the process crashes mid-investigation?" *(State persisted after every transition, Section 12.3 — describe the actual restart test from Section 19.2.)*
4. "How do you know the agent's report isn't hallucinated?" *(Evidence-ID citation requirement in the Reporter's output schema, Section 8.4.)*
5. "Why SQLite instead of Postgres?" *(Section 13.1 — have the real tradeoff reasoning ready, not just 'it was simpler.')*
6. "How is this different from just using Docker's own Gordon?" *(Section 3.3's positioning statement — say it like you mean it, not like you memorized it.)*
7. "What's the hardest bug you hit building this?" *(Have a real one — likely candidates: LLM structured-output schema drift, flaky failure-injection tests due to timing, a state-machine race condition. Pick the true one and be ready to describe the actual fix.)*
8. "How would this change if you had to run it against real production infrastructure instead of a homelab?" *(Section 17.3 — the explicit list of what's currently out of scope, and why.)*
9. "What would you do differently if you started over?" *(Have a genuine answer — this question is a trap for people who'll just say 'nothing,' which reads as either dishonest or incurious.)*
10. "How does verification actually work — what stops it from just trusting the fix worked?" *(Section 8.3 — the Verifier re-gathers fresh evidence via read tools, it never trusts the Executor's exit code.)*

---

## 26. Things to Absolutely Avoid

Carried forward and expanded from your own uploaded plan's pitfall list — these are the specific ways this exact project quietly turns into a worse project:

- **Hallucinated tool outputs** — never let an agent's prose substitute for a real tool call; if the Planner/Reporter states a fact, it must cite a `tool_call_id`. Enforce this in the output schema, don't just hope the prompt works.
- **Tight coupling** — if you ever find `orchestrator.py` importing the Docker SDK directly, or a tool function importing PydanticAI, stop and fix the boundary immediately (Section 20).
- **Missing verification** — the single most important discipline in this whole project. Never let "the command exited 0" silently become "the incident is resolved."
- **Unsafe execution** — no arbitrary shell, ever, under any refactor pressure or demo-deadline temptation. This is the one shortcut that would actually undermine the entire thesis of the project if taken.
- **Unstructured logging** — retrofitting structured logs later basically never happens in practice; start with `structlog` on commit 1.
- **Scope creep into a general chatbot** — if you catch yourself adding a free-text "ask Warden anything" endpoint that isn't scoped to the investigation state machine, that's the project quietly turning into exactly the generic-chatbot pattern you set out to avoid.
- **Building the memory system as generic RAG** — it should stay episodic-incident-precedent retrieval (Section 11.1), not a slippery slope into "chat with your logs."
- **Skipping the failure-injection harness because it's tedious** — this is the single piece of infrastructure that makes your demo credible instead of anecdotal. Don't cut it under time pressure; cut something else first.
- **Overclaiming novelty** — never say "nothing like this exists." Use the honest positioning statement (Section 3.3) instead; it's more credible and it's more defensible under follow-up questions.

---

## 27. Resume Bullets

Use these as drafting starting points, adjust to match what you actually built by the time you ship:

- *Designed and built Warden, an autonomous AI SRE for Docker infrastructure, exposed as an MCP server, using a planner–executor–verifier–reporter agent architecture with a typed, allowlisted tool layer and approval-gated write actions — enforcing that destructive infrastructure changes require single-use, parameter-scoped human approval tokens.*
- *Implemented a formal incident state machine with mandatory post-fix verification, ensuring the system cannot mark an incident resolved without independently re-confirming recovery via fresh evidence — reducing false-positive "fixes" common in prompt-only automation.*
- *Built a repeatable chaos-engineering failure-injection harness (OOM kills, dependency outages, bad deploys, disk pressure, slow degradation) used as both integration tests and a live demo, validating end-to-end root-cause diagnosis against known-injected failures.*
- *Exposed the system as a Model Context Protocol (MCP) server with a deliberately scoped tool surface — capabilities, not raw infrastructure access — allowing any MCP client (Claude Desktop, CI pipelines) to drive investigations while preserving the internal approval-gate security boundary.*
- *Designed an evidence-grounded reporting pipeline requiring every factual claim in generated postmortems to cite a specific, stored tool-call ID, eliminating unattributed/hallucinated claims in incident documentation.*
- *Instrumented the full system with structured logging (structlog), Prometheus metrics, and Grafana dashboards, including a "verification pass rate" metric as a direct, ongoing measure of agent trustworthiness.*

---

## 28. README Plan

Keep the actual `README.md` short and demo-forward — this bible is the depth, the README is the hook. Structure:

1. **One-line pitch** + a GIF/short video of the demo script (Section 29) at the very top, above the fold.
2. **"What makes this different"** — a compressed version of Section 3.3's positioning statement, 3–4 sentences max.
3. **Architecture diagram** — the Section 4.1 component diagram, rendered.
4. **Quickstart** — literally copy-pasteable: `git clone`, `docker compose up`, one command to run the demo scenario.
5. **Key design decisions** (bulleted, one line each, linking to the relevant ADR) — approval gates, verification-mandatory state machine, MCP exposure, why SQLite.
6. **Tech stack** badges.
7. **Link to this Project Bible** (`docs/PROJECT_BIBLE.md`) for anyone who wants the full depth — "if you want the full design rationale, roadmap, and architecture decisions, it's all here."
8. **License.**

---

## 29. Demo Script

A concrete, timed script for the 3–5 minute video — write and rehearse this, don't improvise it live.

**0:00–0:20** — One sentence on what Warden is and isn't ("this isn't a chatbot, it's an agent that investigates, fixes, and verifies real infrastructure incidents"). Show the architecture diagram for 3 seconds.

**0:20–0:50** — Show the healthy target stack running (`docker ps`, Grafana dashboard green). Run `scripts/inject_failure.sh oom backend-api` on camera — a real, visible failure, not staged.

**0:50–1:30** — From Claude Desktop, type the goal: "my backend is failing." Show Warden's tool calls streaming (via the SSE endpoint or terminal logs) as it investigates autonomously — logs, stats, dependency checks.

**1:30–2:00** — Show the proposed fix with its blast radius and confidence, sitting in `AWAITING_APPROVAL`. Narrate *why* it's waiting instead of just acting — this is the moment to make Design Principle #2 visible and concrete.

**2:00–2:20** — Approve it from Claude Desktop. Show the restart happening.

**2:20–2:50** — Show verification running fresh read tools, passing, state transitioning to `RESOLVED`. Show the Grafana dashboard's memory/CPU graph visibly recovering in real time if possible — a strong, honest visual.

**2:50–3:20** — Pull up the generated Markdown postmortem, scroll to a claim, point at its evidence citation, click through to the actual stored tool-call record — prove the grounding claim live, don't just assert it.

**3:20–3:40** — One sentence on the MCP angle ("this whole interaction just happened through the Model Context Protocol — any MCP client could have driven this, not just this chat window") and a link to the repo/bible on screen as it ends.

---

## 30. Stretch Goals

Only attempt these after the core roadmap (Section 22) is genuinely done and demo-ready — a finished core beats an ambitious, half-built extension every time a recruiter is deciding how long to look at your GitHub.

- **TUI dashboard** (Textual) for watching an investigation unfold live in the terminal, as an alternative to the Grafana/API view — a nice, unusual visual for a live interview walkthrough.
- **Multi-model comparison mode** — run the same incident through Qwen and Llama 3 side by side, log which one reaches a correct, verified hypothesis faster/more reliably — a small, genuinely interesting eval you could turn into a short write-up.
- **Slack/Discord approval flow** — receive the approval request as a message with Approve/Reject buttons, for a more realistic "on-call engineer's phone" demo moment.
- **A second target-stack "personality"** — a completely different toy stack (e.g., a data pipeline instead of a web backend) to prove the tool abstractions generalize beyond the one stack you built them against.
- **Public "incident museum"** — a static, anonymized export of a handful of real investigation transcripts + reports, published as a small site, so a reviewer can browse real agent reasoning without having to run the stack themselves.

---

*End of Project Bible v0.1. Update this document as decisions change — a stale bible is worse than no bible. Log every meaningful change as a new ADR in `docs/adr/`, and bump the version number at the top when the roadmap or architecture shifts materially.*
