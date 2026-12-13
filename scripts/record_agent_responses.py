"""Capture real agent responses for the replay fixture layer (§19.1).

Runs a real investigation against a live model and serialises every agent
output, in order, to ``tests/fixtures/recordings/<name>.json``. Tests then
replay that transcript deterministically instead of calling a model.

This is the honest answer to "non-deterministic model output vs deterministic
CI": the reasoning in the fixtures is the model's own, captured once, not a
rule engine written to produce the expected answer.

Usage::

    # bring up the target stack, then inject a fault and record the result
    python scripts/record_agent_responses.py dependency_outage
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import subprocess
import sys
import typing
from unittest.mock import patch

import pydantic_ai
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import crud
from app.db.models import Base
from app.db.session import dispose_engine, init_engine
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry

RECORDINGS = pathlib.Path("tests/fixtures/recordings")

# Faults the recorder knows how to set up and tear down.
SCENARIOS: dict[str, dict[str, list[str]]] = {
    "dependency_outage": {
        "inject": ["docker", "stop", "target_postgres"],
        "clean": ["docker", "start", "target_postgres"],
    },
    "backend_down": {
        "inject": ["docker", "stop", "target_backend-api"],
        "clean": ["docker", "start", "target_backend-api"],
    },
}


async def record(name: str, goal: str) -> None:
    """Run a live investigation and write its agent transcript to disk.

    Args:
        name: Scenario name; also the recording's file stem.
        goal: The goal handed to the Orchestrator.
    """
    settings = get_settings()
    scenario = SCENARIOS[name]

    turns: list[dict[str, typing.Any]] = []
    original_run = pydantic_ai.Agent.run

    async def capturing_run(
        self: typing.Any, *args: typing.Any, **kwargs: typing.Any
    ) -> typing.Any:
        result = await original_run(self, *args, **kwargs)
        output = result.output
        turns.append(
            {
                "output_type": type(output).__name__,
                "output": json.loads(output.model_dump_json()),
            }
        )
        print(f"  captured turn {len(turns)}: {type(output).__name__}")
        return result

    db = pathlib.Path("./data/recording.db")
    for suffix in ("", "-wal", "-shm"):
        with contextlib.suppress(Exception):
            pathlib.Path(str(db) + suffix).unlink()

    engine = await init_engine(db)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    docker = DockerClientWrapper(settings.docker_base_url, settings.managed_container_prefix)
    await docker.connect()
    registry = create_registry(docker)

    print(f"[inject] {' '.join(scenario['inject'])}")
    subprocess.run(scenario["inject"], capture_output=True, check=False)
    await asyncio.sleep(3)

    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            orchestrator = Orchestrator(session, registry)
            with patch.object(pydantic_ai.Agent, "run", capturing_run):
                state = await orchestrator.investigate(goal=goal)
                await session.commit()
                print(f"[investigate] reached {state}")

                # Continue through the rest of the lifecycle so the recording
                # covers approval, execution, verification and reporting — the
                # full path the MCP E2E test drives.
                if state is IncidentState.AWAITING_APPROVAL:
                    incident_id = orchestrator.incident_id or ""
                    approval = await crud.get_pending_approval(session, incident_id)
                    if approval is None:
                        raise RuntimeError("no pending approval to record against")

                    await orchestrator.approve(approval.token)
                    await orchestrator.execute_fix(
                        tool_name=approval.tool_name,
                        params_dict=json.loads(approval.params_json),
                        approval_token=approval.token,
                    )
                    passed, _evidence, _explanation = await orchestrator.run_verification_loop()
                    await session.commit()
                    print(f"[verify] passed={passed} state={orchestrator.current_state}")
                    state = orchestrator.current_state or state

            print(f"[result] final state: {state}")
    finally:
        print(f"[clean] {' '.join(scenario['clean'])}")
        subprocess.run(scenario["clean"], capture_output=True, check=False)
        await docker.close()
        await dispose_engine()

    RECORDINGS.mkdir(parents=True, exist_ok=True)
    out = RECORDINGS / f"{name}.json"
    out.write_text(json.dumps(turns, indent=2), encoding="utf-8")
    print(f"[written] {out} ({len(turns)} turns)")


def main() -> None:
    """CLI entry point."""
    name = sys.argv[1] if len(sys.argv) > 1 else "dependency_outage"
    if name not in SCENARIOS:
        raise SystemExit(f"Unknown scenario '{name}'. Known: {', '.join(SCENARIOS)}")
    goal = sys.argv[2] if len(sys.argv) > 2 else "my backend is failing"
    asyncio.run(record(name, goal))


if __name__ == "__main__":
    main()
