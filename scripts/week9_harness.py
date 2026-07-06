"""Week 9 milestone verification — E2E stdio Model Context Protocol (MCP) Harness.

Launches Warden's MCP server as a subprocess and acts as a stdio JSON-RPC client,
verifying tool list, initialization sequence, and investigation approval loop.
"""

import asyncio
import json
import subprocess
import sys


async def read_response(stdout: asyncio.StreamReader) -> dict:
    """Read a single newline-terminated JSON-RPC message from the server stdout."""
    line = await stdout.readline()
    if not line:
        raise EOFError("Server closed connection.")
    # Decode JSON
    return json.loads(line.decode("utf-8"))


async def run_mcp_harness() -> None:
    print("[INFO] Starting Warden MCP Server Subprocess E2E Stdio verification...")

    import os
    env = os.environ.copy()
    env["WARDEN_MOCK_AGENT"] = "true"

    # Spawn server process
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.mcp.server",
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
        token = result["approval_token"]
        assert inc_id is not None
        assert token is not None
        print(f"[SUCCESS] Investigation started. ID: {inc_id}. Token: {token}")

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
        assert approve_content["status"] == "resolved"
        assert approve_content["verification_passed"] is True
        print("[SUCCESS] Fix execution and verifier loopback over MCP resolved successfully.")

    finally:
        print("[INFO] Stopping Warden MCP server process...")
        proc.terminate()
        await proc.wait()
        print("[SUCCESS] Subprocess stopped.")


def main() -> None:
    asyncio.run(run_mcp_harness())


if __name__ == "__main__":
    main()
