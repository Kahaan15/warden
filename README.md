# Warden 🛡️

> **Autonomous AI Site Reliability Engineer for Docker infrastructure, exposed as a Model Context Protocol (MCP) server.**

---

Warden is not a chatbot that talks about your infrastructure. It is an agent that investigates Docker infrastructure, reasons over real signals (logs, metrics, container state), proposes and (with approval) executes fixes, verifies the outcome, and writes evidence-grounded postmortems.

---

### What Makes It Different
Warden operates under a strict discipline: **the LLM proposes, the system disposes.** The LLM serves as the *intelligence* steering the framework, not the *mechanism* of execution. The entire system is built around a typed tool allowlist, parameter-scoped approval tokens, and a state machine that makes post-fix verification structurally mandatory. It is exposed as an MCP server, making it a reusable operational capability for any MCP-compatible agent.

---

### Component Architecture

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

---

### Tech Stack

- **Core**: Python 3.12, FastAPI, SQLAlchemy (Async/aiosqlite), Alembic
- **Agent Intelligence**: PydanticAI (planned for Week 4)
- **Protocol**: Model Context Protocol (MCP) (planned for Week 9)
- **Observability**: Structlog, Prometheus, Grafana
- **Infrastructure**: Docker, Docker Compose

---

### Key Design Decisions

- **Typed Allowlisted Tools**: No arbitrary shell execution, ever. The agent interacts purely with predefined, schema-validated Python functions.
- **Approval-Gated Mutating Actions**: All write actions (restarts, prunes, pulls) require single-use, parameter-scoped approval tokens.
- **Mandatory Verification**: An incident cannot be resolved without a distinct verification step that gathers fresh evidence.
- **SQLite Storage**: Light, single-file, Postgres-portable storage for incidents and audit logs. See [ADR 001: SQLite over Postgres](docs/adr/001-sqlite-over-postgres.md).
- **Lifespan Async/Sync Split**: Async SQLAlchemy for fast runtime operations, synchronous Alembic for migrations. See [ADR 002: Async/Sync Engine](docs/adr/002-async-sqlalchemy-sync-alembic.md).

---

### Quickstart (Week 1 Foundations)

#### 1. Setup Environment
Copy the example environment file and install dependencies:
```bash
cp .env.example .env
pip install -e ".[dev]"
```

#### 2. Run Tests & Harness
Ensure all unit tests pass:
```bash
pytest tests/unit/ -v
```
Run the Week 3 process-restart survival verification harness:
```bash
python scripts/week3_harness.py
```

#### 3. Spin up Target Infrastructure ("The Patient")
```bash
docker compose -f infra/docker-compose.target.yml up -d --build
```
Seed the target stack:
```bash
./scripts/seed_target_stack.sh
```

#### 4. Spin up Warden Stack
```bash
docker compose -f infra/docker-compose.yml up -d --build
```

#### 5. Verify Health
Verify Warden is running and has connected to its database:
```bash
curl http://localhost:8000/healthz
curl http://localhost:8000/readyz
```

---

### In-Depth Documentation

For the complete project scope, roadmap, design principles, security model, and implementation details, refer to the [Warden Project Bible](docs/PROJECT_BIBLE.md).

### License
MIT
