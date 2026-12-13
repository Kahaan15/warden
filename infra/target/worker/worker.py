import os
import sys
import time

import redis

REDIS_HOST = os.getenv("REDIS_HOST", "target_redis")


def main():
    print(f"Target worker starting. Connecting to Redis at {REDIS_HOST}...", flush=True)
    try:
        r = redis.Redis(host=REDIS_HOST, socket_timeout=2)
        r.ping()
        print("Connected to Redis successfully.", flush=True)
    except Exception as e:
        print(f"Failed to connect to Redis: {e}", file=sys.stderr, flush=True)
        sys.exit(1)

    print("Entering worker task loop...", flush=True)
    while True:
        try:
            # Check connection
            r.ping()
            # Perform mock work
            task = r.lpop("target_tasks")
            if task:
                print(f"Processing task: {task.decode('utf-8')}", flush=True)
            else:
                # No task, sleep a bit
                time.sleep(1)
        except Exception as e:
            print(f"Redis connection lost: {e}", file=sys.stderr, flush=True)
            sys.exit(2)


if __name__ == "__main__":
    main()
