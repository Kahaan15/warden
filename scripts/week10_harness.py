"""Week 10 milestone verification — E2E REST authentication and Prometheus metrics harness.

Spawns the Warden API server as a subprocess, runs auth validation checks,
triggers incident creation, and confirms `/metrics` collects and serves instrumentation.
"""

import asyncio
import contextlib
import os
import subprocess
import sys

import httpx


async def run_week10_harness() -> None:
    print("[INFO] Starting Week 10 Verification Harness...")

    # Configure env for test
    env = os.environ.copy()
    env["WARDEN_API_TOKEN"] = "harness-secret-token"
    # Use temporary sqlite DB
    env["WARDEN_DB_PATH"] = "harness_week10.db"
    # This harness exercises auth and the metrics endpoint, not investigations.
    # Creating an incident now starts one in the background, which would call
    # the model, so the harness drives the state machine by hand instead.
    env["WARDEN_AUTO_INVESTIGATE"] = "false"

    # Clean previous database if it exists
    if os.path.exists("harness_week10.db"):
        with contextlib.suppress(Exception):
            os.remove("harness_week10.db")

    # Start FastAPI server
    print("[INFO] Launching Warden API Server on port 8002...")
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:create_app",
        "--factory",
        "--host",
        "127.0.0.1",
        "--port",
        "8002",
        "--log-level",
        "warning",
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    # Poll for startup rather than guessing. A fixed sleep is a race: the app
    # now connects to Docker during lifespan, so start-up time varies.
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8002") as probe:
        for _ in range(60):
            try:
                if (await probe.get("/healthz", timeout=1.0)).status_code == 200:
                    break
            except Exception:
                pass
            if proc.returncode is not None:
                stderr = b""
                if proc.stderr is not None:
                    stderr = await proc.stderr.read()
                raise RuntimeError(
                    f"server exited during startup (code {proc.returncode}): "
                    f"{stderr.decode('utf-8', errors='replace')[-2000:]}"
                )
            await asyncio.sleep(0.5)
        else:
            raise RuntimeError("server did not become healthy within 30s")

    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8002") as client:
            # 1. Test Endpoint Liveness / Health
            print("[INFO] Testing GET /healthz (liveness endpoint)...")
            res = await client.get("/healthz")
            assert res.status_code == 200
            print("[SUCCESS] GET /healthz is alive and healthy.")

            # 2. Test Security: POST /incidents fails with 401 if missing Authorization header
            print("[INFO] Testing POST /incidents (unauthorized - missing token)...")
            res = await client.post("/incidents/", json={"goal": "Test Week 10 goal"})
            assert res.status_code == 401
            print(
                "[SUCCESS] POST /incidents returned 401 Unauthorized "
                "as expected when token is missing."
            )

            # 3. Test Security: POST /incidents fails with 401 if token is incorrect
            print("[INFO] Testing POST /incidents (unauthorized - invalid token)...")
            headers = {"Authorization": "Bearer wrong-token"}
            res = await client.post(
                "/incidents/", json={"goal": "Test Week 10 goal"}, headers=headers
            )
            assert res.status_code == 401
            print(
                "[SUCCESS] POST /incidents returned 401 Unauthorized "
                "as expected when token is invalid."
            )

            # 4. Test Security: POST /incidents succeeds with 201 if token is correct
            print("[INFO] Testing POST /incidents (authorized - valid token)...")
            headers = {"Authorization": "Bearer harness-secret-token"}
            res = await client.post(
                "/incidents/", json={"goal": "Test Week 10 goal"}, headers=headers
            )
            assert res.status_code == 201
            incident_data = res.json()
            incident_id = incident_data["incident_id"]
            print(
                f"[SUCCESS] POST /incidents successfully authorized. "
                f"Created incident: {incident_id}."
            )

            # 5. Test Observability: GET /metrics exposes Prometheus metrics
            print("[INFO] Testing GET /metrics/ (Prometheus endpoint)...")
            res = await client.get("/metrics/")
            assert res.status_code == 200
            metrics_payload = res.text

            # Print all lines containing 'warden' for debugging
            print("[INFO] All collected 'warden' metrics:")
            sample_printed = False
            for line in metrics_payload.splitlines():
                if "warden" in line:
                    print(f"  {line}")
                    sample_printed = True

            assert "warden_incidents" in metrics_payload, (
                "Metric warden_incidents was not found in metrics payload."
            )
            assert sample_printed, "No 'warden' metrics were found in metrics payload."

    finally:
        print("[INFO] Shutting down Warden API Server...")
        proc.terminate()
        await proc.wait()

        # Clean up temp db
        if os.path.exists("harness_week10.db"):
            with contextlib.suppress(Exception):
                os.remove("harness_week10.db")
        print("[SUCCESS] Verification completed and temporary environment cleaned.")


def main() -> None:
    asyncio.run(run_week10_harness())


if __name__ == "__main__":
    main()
