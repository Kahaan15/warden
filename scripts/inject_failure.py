"""CLI utility to manually trigger failure injection scenarios (§18, Week 8)."""

import argparse
import asyncio
import sys

from tests.failure_injection.scenarios import get_scenario


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Trigger SRE failure injection scenarios against the target compose stack."
    )
    parser.add_argument(
        "--scenario",
        type=str,
        required=True,
        choices=["oom_kill", "dependency_outage", "bad_deploy", "disk_pressure", "slow_death"],
        help="Name of the scenario to run.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Clean/restore the target stack instead of injecting the failure.",
    )

    args = parser.parse_args()

    try:
        scenario = get_scenario(args.scenario)
        if args.clean:
            print(f"[INFO] Cleaning up scenario '{args.scenario}'...")
            await scenario.clean()
            print(f"[SUCCESS] Cleanup for '{args.scenario}' completed successfully.")
        else:
            print(f"[INFO] Injecting failure scenario '{args.scenario}'...")
            await scenario.inject()
            print(f"[SUCCESS] Failure '{args.scenario}' successfully injected.")

    except Exception as e:
        print(f"[ERROR] Action failed: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
