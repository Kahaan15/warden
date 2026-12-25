import os
import shutil
import sys
import tempfile
import time

import psycopg2
import redis
from fastapi import FastAPI, Response, status

# Fault switch for Warden's failure-injection harness (§18). The scenarios set
# it through docker compose, so injecting a fault never edits this file — an
# interrupted test run cannot leave a broken source file in the repository.
#   bad_deploy  — the new "release" crashes on start-up
#   slow_death  — the service stays up, but its health check degrades
FAULT_MODE = os.getenv("FAULT_MODE", "").strip()

if FAULT_MODE == "bad_deploy":
    raise RuntimeError("Deliberate Bad Deploy Crash: release 2.0 failed to initialise")

app = FastAPI(title="Target Backend API")

# Memory leak simulation list
LEAK_LIST = []

# Fetch configuration from environment variables
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "target_postgres")
POSTGRES_USER = os.getenv("POSTGRES_USER", "target")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "target_dev_password")
POSTGRES_DB = os.getenv("POSTGRES_DB", "targetdb")
REDIS_HOST = os.getenv("REDIS_HOST", "target_redis")
DATA_DIR = os.getenv("DATA_DIR", "/data")


def check_storage():
    """Write a small temporary file to the data volume; raises OSError if it is full."""
    with tempfile.NamedTemporaryFile(dir=DATA_DIR, buffering=0) as probe:
        probe.write(b"0" * 4096)


@app.get("/health")
def health_check(response: Response):
    """Checks Postgres, Redis and data-volume writes. Returns 503 if any fail."""
    if FAULT_MODE == "slow_death":
        time.sleep(5)  # Latency degradation, while still answering "healthy"

    checks = {}

    # Check Postgres
    try:
        conn = psycopg2.connect(
            host=POSTGRES_HOST,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            dbname=POSTGRES_DB,
            connect_timeout=2,
        )
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")
        conn.close()
        checks["postgres"] = True
    except Exception as e:
        checks["postgres"] = False
        print(f"Postgres health check failed: {e}", file=sys.stderr)

    # Check Redis
    try:
        r = redis.Redis(host=REDIS_HOST, socket_timeout=2)
        r.ping()
        checks["redis"] = True
    except Exception as e:
        checks["redis"] = False
        print(f"Redis health check failed: {e}", file=sys.stderr)

    # Check the data volume
    storage = {"path": DATA_DIR}
    try:
        usage = shutil.disk_usage(DATA_DIR)
        storage.update(used_bytes=usage.used, free_bytes=usage.free, total_bytes=usage.total)
        check_storage()
        checks["storage"] = True
    except OSError as e:
        checks["storage"] = False
        print(f"Write to {DATA_DIR} failed: {e}", file=sys.stderr)

    all_ok = all(checks.values())
    if not all_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "healthy" if all_ok else "unhealthy",
        "checks": checks,
        "storage": storage,
    }


@app.get("/api/data")
def get_data():
    """Performs a simple query against Postgres."""
    try:
        conn = psycopg2.connect(
            host=POSTGRES_HOST,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            dbname=POSTGRES_DB,
            connect_timeout=2,
        )
        with conn.cursor() as cursor:
            # We can create a simple table if it doesn't exist, or just query SELECT 1
            cursor.execute("SELECT * FROM information_schema.tables LIMIT 1")
            res = cursor.fetchall()
        conn.close()
        return {"status": "ok", "db_result": str(res)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.get("/api/export")
def memory_leak():
    """Simulates a memory leak to trigger container OOM kill."""
    # Append 10MB of data to global list
    LEAK_LIST.append("X" * (10 * 1024 * 1024))
    return {"message": "Export completed", "current_leak_size_mb": len(LEAK_LIST) * 10}
