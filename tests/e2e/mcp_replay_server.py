"""Run the MCP server with recorded agent responses (§19.1, §19.4).

The E2E test drives a full incident lifecycle over MCP stdio: start an
investigation, poll its status, approve the proposed fix, and assert the
incident resolves. That needs deterministic agent behaviour, but it must not
need a rule engine baked into ``app/``.

This runner sits entirely in ``tests/``. It installs the replay layer over
``pydantic_ai.Agent.run`` and then hands control to the real, unmodified MCP
server, so the transport, orchestrator, state machine, approval gate and
persistence layers are all exercised for real — only the model is replayed.

Usage (spawned as a subprocess by the harness and the E2E test)::

    python -m tests.e2e.mcp_replay_server [recording_name]
"""

from __future__ import annotations

import sys

import pydantic_ai

from tests.fixtures.agent_replay import build_replay, load_recording


def main() -> None:
    """Install the replay layer, then run the real MCP server."""
    recording = sys.argv[1] if len(sys.argv) > 1 else "dependency_outage"

    turns = load_recording(recording)
    # Turns are replayed strictly in order across every agent. A recording must
    # therefore cover the whole lifecycle the caller drives — planner turns,
    # then the verifier and reporter turns after approval. Running past its end
    # raises RecordingExhaustedError rather than inventing a response.
    pydantic_ai.Agent.run = build_replay(turns)  # type: ignore[method-assign]

    from app.mcp.server import main as run_mcp_server

    run_mcp_server()


if __name__ == "__main__":
    main()
