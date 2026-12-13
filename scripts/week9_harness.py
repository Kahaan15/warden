"""Week 9 milestone verification — E2E stdio Model Context Protocol (MCP) Harness.

Launches Warden's MCP server as a subprocess and acts as a stdio JSON-RPC client,
verifying tool list, initialization sequence, and investigation approval loop.
"""

import asyncio
import json
import subprocess
import sys
import typing


async def read_response(stdout: asyncio.StreamReader) -> dict[str, typing.Any]:
    """Read a single newline-terminated JSON-RPC message from the server stdout."""
    line = await stdout.readline()
    if not line:
        raise EOFError("Server closed connection.")
    # Decode JSON
    payload: dict[str, typing.Any] = json.loads(line.decode("utf-8"))
    return payload


async def run_mcp_harness() -> None:
    print("[INFO] Starting Warden MCP Server Subprocess E2E Stdio verification...")

    import os

    env = os.environ.copy()
    # Deterministic agent behaviour comes from a recorded transcript in tests/,
    # not from a flag inside app/ (ADR-013). The server itself is unmodified.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.e2e.mcp_replay_server",
        "dependency_outage",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
    )

    assert proc.stdin is not None
    assert proc.stdout is not None

    try:
        # 1. Send Initialize Request
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "week9-harness-client", "version": "1.0"},
            },
        }
        print("[INFO] Sending 'initialize' request...")
        proc.stdin.write(json.dumps(init_req).encode("utf-8") + b"\n")
        await proc.stdin.drain()

        # Read initialize response
        resp = await read_response(proc.stdout)
        assert resp["id"] == 1
        assert "capabilities" in resp["result"]
        print("[SUCCESS] Received 'initialize' response from Warden MCP Server.")

        # 2. Send Initialized Notification
        initialized_notification = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }
        print("[INFO] Sending 'notifications/initialized' notification...")
        proc.stdin.write(json.dumps(initialized_notification).encode("utf-8") + b"\n")
        await proc.stdin.drain()

        # 3. List Tools Request
        list_req = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
        }
        print("[INFO] Sending 'tools/list' request...")
        proc.stdin.write(json.dumps(list_req).encode("utf-8") + b"\n")
        await proc.stdin.drain()

        resp = await read_response(proc.stdout)
        assert resp["id"] == 2
        tools = resp["result"]["tools"]
        names = [t["name"] for t in tools]
        assert "start_investigation" in names
        assert "get_incident_status" in names
        assert "approve_action" in names
        print("[SUCCESS] Exposing Warden capabilities as MCP tools verified.")

        # 4. Trigger start_investigation
        start_req = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "start_investigation",
                "arguments": {"goal": "backend api container crashed"},
            },
        }
        print("[INFO] Calling tool 'start_investigation' over stdio JSON-RPC...")
        proc.stdin.write(json.dumps(start_req).encode("utf-8") + b"\n")
        await proc.stdin.drain()

        resp = await read_response(proc.stdout)
        assert resp["id"] == 3
        # Output is text content containing JSON
        content_text = resp["result"]["content"][0]["text"]
        result = json.loads(content_text)

        inc_id = result["incident_id"]
        assert inc_id is not None
        print(f"[SUCCESS] Investigation accepted. ID: {inc_id}")

        # start_investigation returns immediately and investigates in the
        # background: a synchronous call would block an MCP client for the whole
        # investigation. Poll get_incident_status until a fix awaits approval.
        token = None
        state = None
        for attempt in range(60):
            status_req = {
                "jsonrpc": "2.0",
                "id": 100 + attempt,
                "method": "tools/call",
                "params": {
                    "name": "get_incident_status",
                    "arguments": {"incident_id": inc_id},
                },
            }
            proc.stdin.write(json.dumps(status_req).encode("utf-8") + b"\n")
            await proc.stdin.drain()
            status_resp = await read_response(proc.stdout)
            status = json.loads(status_resp["result"]["content"][0]["text"])
            state = status["state"]
            token = status.get("approval_token")
            if token:
                break
            if state in ("RESOLVED", "ESCALATED", "CLOSED_NO_ACTION", "EXPIRED"):
                break
            await asyncio.sleep(1)

        assert token is not None, f"no approval token appeared; last state was {state}"
        print(f"[SUCCESS] Investigation reached {state}. Token: {token}")

        # 5. Approve Action
        approve_req = {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "approve_action",
                "arguments": {
                    "incident_id": inc_id,
                    "approval_token": token,
                    "decision": "approve",
                },
            },
        }
        print("[INFO] Calling tool 'approve_action' over stdio JSON-RPC...")
        proc.stdin.write(json.dumps(approve_req).encode("utf-8") + b"\n")
        await proc.stdin.drain()

        resp = await read_response(proc.stdout)
        assert resp["id"] == 4
        approve_content = json.loads(resp["result"]["content"][0]["text"])

        # The recorded transcript drives this deterministically. In the captured
        # run the Verifier rejected the first fix, so the state machine loops
        # back to INVESTIGATING rather than resolving — which is the §4.4 edge
        # this project exists to demonstrate, exercised end to end over MCP.
        assert "verification_passed" in approve_content
        assert approve_content["state"] in (
            "RESOLVED",
            "INVESTIGATING",
            "ESCALATED",
        ), approve_content
        if approve_content["verification_passed"]:
            assert approve_content["state"] == "RESOLVED"
            print("[SUCCESS] Fix executed and verified over MCP; incident RESOLVED.")
        else:
            assert approve_content["state"] in ("INVESTIGATING", "ESCALATED")
            print(
                "[SUCCESS] Fix executed over MCP; Verifier rejected it and the state "
                f"machine looped back to {approve_content['state']} "
                "(verification is mandatory, not advisory)."
            )

    finally:
        print("[INFO] Stopping Warden MCP server process...")
        proc.terminate()
        await proc.wait()
        print("[SUCCESS] Subprocess stopped.")


def main() -> None:
    asyncio.run(run_mcp_harness())


if __name__ == "__main__":
    main()
