# ADR 010: Model Context Protocol (MCP) Server Adapter Design

## Status
Approved

## Context
Warden needs to be exposed as an integration service for third-party LLM agents, CI pipelines, and developer tooling (like Claude Desktop and Cursor). Exposing a custom REST API alone is insufficient because it requires building client integrations from scratch. Exposing Warden's operational workflows via Model Context Protocol (MCP) provides standard, out-of-the-box compatibility with the modern AI ecosystem.

## Decision
We make the following design decisions:
1. **Stdio Transport Bridge**:
   - Utilize standard input/output (`stdin`/`stdout`) streams for local process integration, ensuring compatibility with Claude Desktop's default local configuration.
2. **Logging Separation**:
   - Explicitly configure standard python logging and structured `structlog` frameworks to output strictly to `sys.stderr`. Any arbitrary print or stdout output is forbidden because writing raw text to `stdout` will corrupt the JSON-RPC communication frames and crash the client connection.
3. **Encapsulated Capability Boundary**:
   - Expose only high-level workflow tools (`start_investigation`, `get_incident_status`, and `approve_action`) to the MCP client catalog.
   - Keep internal write tools (`restart_container`, `docker_prune`, etc.) private from the tool surface. Bypassing Warden's internal state machine or human approval gate is impossible, enforcing security at the adapter boundary.
4. **OS Shell Security Boundary**:
   - stdio transport implies the client launches the MCP server process locally. Access controls are thus implicitly inherited from the local OS user permissions running the host client.

## Consequences
- **Ecosystem Portability**: Warden can be connected to Claude Desktop or Cursor immediately via local configs.
- **Rigor & Safety**: Clients are restricted to calling capabilities rather than raw commands, maintaining Warden's human-in-the-loop and verification rules.
