"""MCP server adapter — tool exposure over MCP protocol.

Week 9 deliverable. Exposes start_investigation, get_incident_status,
approve_action over MCP (§9.3). Dispatches to the same orchestrator
used by the REST API — one source of truth.

Critical: individual infrastructure tools (restart_container, etc.) are
deliberately NOT exposed over MCP in v1 (§9.3 security boundary).
"""
