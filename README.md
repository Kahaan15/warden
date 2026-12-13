# Warden 🛡️

> **Autonomous AI Site Reliability Engineer for Docker infrastructure, exposed as a Model Context Protocol (MCP) server.**

[![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![PydanticAI](https://img.shields.io/badge/PydanticAI-FF4081?style=flat)](https://github.com/pydantic/pydantic-ai)
[![Model Context Protocol](https://img.shields.io/badge/MCP-007ACC?style=flat)](https://modelcontextprotocol.io)
[![Prometheus](https://img.shields.io/badge/Prometheus-E6522C?style=flat&logo=prometheus&logoColor=white)](https://prometheus.io)
[![Grafana](https://img.shields.io/badge/Grafana-F46800?style=flat&logo=grafana&logoColor=white)](https://grafana.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

Warden is not a chatbot that talks about your infrastructure. It is an agent that investigates Docker infrastructure, reasons over real signals (logs, metrics, container state), proposes and — with approval — executes fixes, verifies the outcome, and writes evidence-grounded postmortems.

---

### What Makes It Different

Warden operates under a strict discipline: **the LLM proposes, the system disposes.** The LLM is the *intelligence* steering the framework, not the *mechanism* of execution.

That discipline is enforced structurally, not by prompting:

- **A write tool cannot execute without an approval token** scoped to that exact tool and those exact parameters — checked at the Executor *and* at `BaseTool`, so there is no bypass route off the registry.
- **An executed fix stays on the record.** The write tool's audit row is committed before verification starts, so a verifier crash escalates the incident instead of erasing the evidence of what ran.
- **A Planner cannot even name a write tool** in an investigation step. Tool names are `Literal` types over the registry allowlist, so an out-of-scope tool fails schema validation before the Orchestrator sees it.
- **An incident cannot reach `RESOLVED` without passing through `VERIFYING`**, where a Verifier re-gathers fresh evidence rather than trusting an exit code.
- **Report citations are checked against the audit trail.** Any `tool_call_id` that matches no stored call is stripped and counted in `warden_ungrounded_citations_total` — because during a real run the model cited three tool calls when only one had happened.

---

### Component Architecture

```mermaid
flowchart TB
    subgraph Clients
        MCPClient[MCP Client<br/>Claude Desktop / your own agent]
        HTTPClient[Direct HTTP client<br/>curl / test harness]
    end

    subgraph Warden["Warden (API process and MCP stdio process, one shared codebase)"]
        API[API Layer<br/>FastAPI process]
        MCPServer[MCP Server<br/>separate stdio process]
        Orchestrator[Investigation Orchestrator<br/>drives the state machine]
        Planner[Planner Agent]
        Executor[Executor + Approval Gate]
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
        Proxy[Docker Socket Proxy<br/>restricted API surface]
        Docker[Docker Engine]
        Containers[Running Containers]
    end

    subgraph ObservabilityStack["Observability"]
        Prometheus
        Grafana
        cAdvisor
        Structlog[Structured Logs]
    end

    subgraph Storage
        SQLite[(SQLite<br/>incidents, audit log, memory)]
    end

    MCPClient -->|MCP protocol| MCPServer
    HTTPClient -->|REST + SSE| API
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
    ReadTools --> Proxy
    WriteTools -->|requires approval token| Proxy
    Proxy --> Docker
    Docker --> Containers
    Orchestrator --> SQLite
    Memory --> SQLite
    Warden -.exports metrics.-> Prometheus
    cAdvisor -.container metrics.-> Prometheus
    Prometheus --> Grafana
    Warden -.emits.-> Structlog
```

The API and the MCP server are two processes built from the same code: both drive the same orchestrator and share one SQLite database, so an incident started over MCP is visible through the API and vice versa.

The detail worth pausing on: **the Tool Registry sits between every agent and the real world.** No agent — Planner, Executor, Verifier or Reporter — touches Docker, the filesystem, or a shell directly.

---

### Tech Stack

- **Core**: Python 3.12, FastAPI, SQLAlchemy (async/aiosqlite), Alembic, Pydantic v2
- **Agents**: PydanticAI, with native JSON-schema structured output
- **Model**: Ollama (`qwen2.5:7b`) + `nomic-embed-text` for episodic memory — no paid API anywhere
- **Integration**: Model Context Protocol over stdio JSON-RPC
- **Observability**: structlog, Prometheus, Grafana, cAdvisor
- **Environment**: Docker, Docker Compose

---

### Quickstart

```bash
git clone https://github.com/Kahaan15/warden.git
cd warden
cp .env.example .env          # every variable is documented in there
pip install -e ".[dev]"
```

**1. Pull the models** (both are needed; the embedding model is separate from the chat model):

```bash
ollama pull qwen2.5:7b
ollama pull nomic-embed-text
```

**2. Start the target stack — "the patient":**

```bash
docker compose -f infra/docker-compose.target.yml up -d --build
```

**3. Start Warden — "the tool":**

```bash
docker compose -f infra/docker-compose.yml up -d --build
curl -s localhost:8000/readyz | jq
# {"status":"ok","version":"0.1.0","checks":{"database":true,"docker":true}}
```

`/readyz` checks Docker as well as the database. If `docker` is `false`, Warden cannot run a single tool — treat it as a failed start, not a warning.

**4. Run an investigation:**

```bash
# The API token is in .env; mutating endpoints reject requests without it.
export WARDEN_API_TOKEN=$(grep '^WARDEN_API_TOKEN=' .env | cut -d= -f2-)

python scripts/inject_failure.py --scenario dependency_outage

curl -s -X POST localhost:8000/incidents/ \
  -H "Authorization: Bearer $WARDEN_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"goal": "my backend is failing"}' | jq

curl -N localhost:8000/incidents/<id>/stream    # watch it work
```

`POST /incidents` returns at once in `RECEIVED`; the investigation runs in the
background and the stream shows each tool call and state change as it is
committed. If verification of an approved fix fails, the incident loops back to
`INVESTIGATING` and a new investigation starts automatically, told which fixes
were already tried. An investigation interrupted by a restart resumes on the
next start-up.

The full walkthrough, including the approval gate and the grounding proof, is in **[docs/demo_script.md](docs/demo_script.md)**.

> **Note on speed:** a six-step investigation against a 7B model on CPU takes roughly 25 minutes. That is the cost of the local-first, zero-API-cost constraint (§1.3.5).

---

### API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/incidents` | Start an investigation (auth + `Idempotency-Key`) |
| `GET` | `/incidents` | List incidents, filterable by state |
| `GET` | `/incidents/{id}` | Full state, history, tool-call log, pending approval |
| `GET` | `/incidents/{id}/stream` | Server-Sent Events stream of progress |
| `GET` | `/incidents/{id}/hypotheses` | Hypothesis evolution with confidence |
| `GET` | `/incidents/{id}/report` | Evidence-cited Markdown postmortem |
| `POST` | `/incidents/{id}/approve` | Approve or reject a proposed write action (auth) |
| `GET` | `/tools` | Introspect the tool allowlist and every input schema |
| `GET` | `/healthz` / `/readyz` | Liveness / readiness |
| `GET` | `/metrics` | Prometheus scrape endpoint |

Errors use a single RFC 7807 `application/problem+json` shape.

---

### Testing

```bash
pytest tests/unit          # ~40s, fully offline, cannot reach the network
pytest tests/integration   # MCP round-trip and real Docker tool calls
pytest tests/failure_injection -m "not live_model"   # chaos mechanics
```

The layers are deliberately different in kind:

- **Unit** — pure logic. Two autouse guards make it structurally impossible for a unit test to call a model or open a socket; `tests/unit/test_isolation_guards.py` asserts those guards actually fire.
- **Integration / E2E** — real orchestrator, real state machine, real persistence, with agent responses **replayed from a recorded transcript** of a genuine run (`tests/fixtures/recordings/`). Deterministic, and it cannot fake a diagnosis because a recording is a transcript, not a decision procedure.
- **Failure injection** — five chaos scenarios against live Docker. The mechanics run offline; **diagnosis quality runs against a live model** and asserts Warden's own hypothesis matches the injected fault by embedding similarity:

```bash
pytest tests/failure_injection/test_diagnosis_quality.py -m live_model -v   # slow, needs Ollama
```

Those tests can legitimately fail. A scenario the model cannot diagnose is real information about the system, not a broken test.

Milestone harnesses (`scripts/harnesses/week3_harness.py` … `week10_harness.py`) each demonstrate one roadmap milestone end to end — including `week6_harness.py`, which proves the loop-back edge by making the *first* fix insufficient.

---

### Use It From an MCP Client

Warden exposes three capabilities over MCP stdio: `start_investigation`,
`get_incident_status`, and `approve_action`. Add it to
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "warden": {
      "command": "python",
      "args": ["-m", "app.mcp.server"],
      "env": {
        "WARDEN_DB_PATH": "C:/absolute/path/to/warden/data/warden.db",
        "WARDEN_ENV": "development",
        "WARDEN_LLM_MODEL": "ollama:qwen2.5:7b",
        "WARDEN_LLM_BASE_URL": "http://localhost:11434/v1",
        "WARDEN_EMBEDDING_MODEL": "nomic-embed-text"
      }
    }
  }
}
```

Point `WARDEN_DB_PATH` at the same database the API uses if you want both to see
the same incidents. The server starts even when Docker is not running: status
queries work, and `start_investigation` / `approve_action` reply that Docker is
unreachable instead of failing silently.

`start_investigation` returns immediately with an incident ID and runs the
investigation in the background — a 25-minute synchronous call would time out any
MCP client. Poll `get_incident_status` until the state is `AWAITING_APPROVAL`,
then call `approve_action` with the token it returns.

**The security boundary worth noting:** the individual infrastructure tools
(`restart_container`, `docker_prune`, …) are deliberately *not* exposed over MCP.
A client can ask Warden to investigate, and can approve or reject what Warden
proposes. It cannot bypass the planner/verifier loop and call a write tool
directly. The MCP surface exposes capabilities, not raw infrastructure access.

---

### Key Design Decisions

Every non-trivial choice is an Architecture Decision Record:

- **[ADR 001: SQLite over Postgres](docs/adr/001-sqlite-over-postgres.md)** — single-node, low write volume, zero operational overhead.
- **[ADR 002: Async/Sync Engine](docs/adr/002-async-sqlalchemy-sync-alembic.md)** — async runtime access, sync Alembic CLI.
- **[ADR 003: aiodocker over docker-py](docs/adr/003-aiodocker-over-docker-py.md)** — non-blocking Docker calls.
- **[ADR 004: Explicit State Machine](docs/adr/004-explicit-state-machine-over-implicit.md)** — illegal transitions raise, never happen silently.
- **[ADR 005: PydanticAI over LangChain](docs/adr/005-pydantic-ai-over-langchain.md)** — typed structured output over framework abstraction.
- **[ADR 006: Approval Token Design](docs/adr/006-approval-token-design.md)** — single-use, parameter-scoped tokens.
- **[ADR 007: Verifier Agent Design](docs/adr/007-verifier-agent-design.md)** — expected outcome declared *before* the fix.
- **[ADR 008: Reporter / Memory](docs/adr/008-reporter-agent-memory-system.md)** — grounded postmortems, embedded incident memory.
- **[ADR 009: Failure Injection Harness](docs/adr/009-failure-injection-harness-design.md)** — repeatable chaos as test fixture and demo.
- **[ADR 010: MCP Server Adapter](docs/adr/010-mcp-server-adapter-design.md)** — stdio JSON-RPC, capabilities not raw access.
- **[ADR 011: Observability and Security](docs/adr/011-observability-security-hardening.md)** — bearer auth and Prometheus telemetry.
- **[ADR 012: Native Structured Output](docs/adr/012-native-structured-output-and-schema-enforced-tool-calls.md)** — why tool-calling mode fails against Ollama, and why tool names are types.
- **[ADR 013: Test Isolation and Record/Replay](docs/adr/013-test-isolation-and-the-record-replay-fixture-layer.md)** — deterministic CI without a rule engine pretending to be a model.
- **[ADR 014: Structural Enforcement of the Safety Model](docs/adr/014-structural-enforcement-of-the-safety-model.md)** — the approval gate, tool limits, injection defence, and the Docker socket proxy.
- **[ADR 015: Background Runner and Durable Transactions](docs/adr/015-background-runner-and-durable-transaction-boundaries.md)** — investigations that actually run, a loop-back edge that is driven, and an audit trail a verifier crash cannot erase.

---

### In-Depth Documentation

- **[Project Bible](docs/PROJECT_BIBLE.md)** — full design rationale, threat model, schema, roadmap.
- **[Project Status](docs/PROJECT_STATUS.md)** — hands-on audit of the implementation against the Bible, verified by execution rather than assertion.
- **[Demo Script](docs/demo_script.md)** — the timed walkthrough.
- **[Diagrams](docs/diagrams/)** — architecture, sequence and state diagrams.

### Honest Positioning

Warden isn't trying to out-build Docker's own Gordon or a funded AIOps company. It is a from-scratch demonstration that the hard, interesting part of "AI SRE" isn't the prompting — it's the engineering discipline around it: a typed tool layer instead of shell access, a verification step that is structurally mandatory instead of implied, and an MCP-server interface so the agent is a reusable service rather than a bespoke chat UI tied to one vendor.

### License

MIT — see [LICENSE](LICENSE).
