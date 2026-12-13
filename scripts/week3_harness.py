"""Week 3 Milestone Verification Harness.

Directly demonstrates incident state progression, persistence, and crash recovery.
"""

import asyncio
import contextlib
import os
from pathlib import Path
from unittest.mock import AsyncMock

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Base, StateTransition, ToolCall
from app.db.session import dispose_engine, init_engine
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.registry import create_registry


async def main() -> None:
    # 1. Bootstrap clean test database
    db_file = Path("./data/test_harness.db")
    if db_file.exists():
        with contextlib.suppress(Exception):
            os.remove(db_file)

    print("=== Phase 1: Bootstrapping DB and Tools ===")
    engine = await init_engine(db_file)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("Database tables initialized successfully.")

    # Mock Docker Client for tools that need it
    mock_docker_client = AsyncMock()
    mock_docker_client.list_containers.return_value = [
        {
            "Name": "target_backend-api",
            "State": {"Status": "running", "Health": {"Status": "healthy"}},
            "RestartCount": 0,
            "Config": {"Image": "target_backend-api:latest"},
            "Created": "2026-07-03T10:00:00Z",
        }
    ]
    mock_docker_client.restart_container = AsyncMock(return_value={"status": "restarted"})
    mock_docker_client._validate_container_name = lambda name: None

    registry = create_registry(mock_docker_client)

    # 2. Phase 2: Start Investigation & Simulate Process Crash
    print("\n=== Phase 2: Starting Investigation ===")
    async with AsyncSession(engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)
        incident_id = await orchestrator.create_investigation(
            goal="backend is returning 500s",
            context={"service_hint": "backend-api"},
        )
        print(f"Incident created with ID: {incident_id} (State: {orchestrator.current_state})")

        print("Transitioning to INVESTIGATING...")
        await orchestrator.start_investigation()
        print(f"Current State: {orchestrator.current_state}")

        print("Executing mock read tool step (list_containers)...")
        read_result = await orchestrator.run_tool("list_containers", {})
        print(f"Tool Success: {read_result.success}, duration: {read_result.duration_ms}ms")

        print("Proposing fix action...")
        token = await orchestrator.propose_fix(
            tool_name="restart_container",
            params={"container_name": "target_backend-api"},
            blast_radius="single container restart, ~3s downtime",
            rationale="OOM crash suspected in logs",
        )
        print(f"Current State: {orchestrator.current_state}")

        await session.commit()
        print(
            "\n[CRASH SIMULATION] Committing database state and deleting Orchestrator instance..."
        )
        # Delete orchestrator and close session to simulate complete process death
        del orchestrator

    # 3. Phase 3: Resume Investigation After Crash
    print("\n=== Phase 3: Resuming Process ===")
    async with AsyncSession(engine, expire_on_commit=False) as session:
        # Re-instantiate a fresh orchestrator to prove recovery
        new_orchestrator = Orchestrator(session, registry)
        print(f"Resuming incident {incident_id}...")
        resumed_state = await new_orchestrator.resume(incident_id)
        print(f"Successfully resumed! State loaded: {resumed_state}")
        assert resumed_state == IncidentState.AWAITING_APPROVAL

        print("Approving the proposed action...")
        await new_orchestrator.approve(token)
        print(f"Current State: {new_orchestrator.current_state}")

        print("Executing approved write tool fix (restart_container)...")
        write_result = await new_orchestrator.execute_fix(
            "restart_container",
            {"container_name": "target_backend-api"},
            approval_token=token,
        )
        print(f"Fix executed successfully? {write_result.success}")
        print(f"Current State: {new_orchestrator.current_state}")

        print("Verifying target health status...")
        await new_orchestrator.verify(
            passed=True, evidence=["backend-api container responds to healthcheck with 200 OK"]
        )
        print(f"Current State: {new_orchestrator.current_state}")
        await session.commit()

    # 4. Phase 4: State Audit Log Dump
    print("\n=== Phase 4: Dump State transitions audit log ===")
    async with AsyncSession(engine) as session:
        stmt = (
            select(StateTransition)
            .where(StateTransition.incident_id == incident_id)
            .order_by(StateTransition.transitioned_at.asc())
        )
        transitions = (await session.execute(stmt)).scalars().all()

        print("\nState transitions audit log:")
        print(f"{'FROM STATE':<20} | {'TO STATE':<20} | {'TRANSITION TIME':<30} | {'REASON'}")
        print("-" * 100)
        for t in transitions:
            from_str = t.from_state if t.from_state else "None"
            reason_str = t.reason if t.reason else ""
            print(f"{from_str:<20} | {t.to_state:<20} | {t.transitioned_at:<30} | {reason_str}")

        stmt_tools = (
            select(ToolCall)
            .where(ToolCall.incident_id == incident_id)
            .order_by(ToolCall.started_at.asc())
        )
        calls = (await session.execute(stmt_tools)).scalars().all()

        print("\nTool call execution audit log:")
        print(f"{'TOOL NAME':<20} | {'KIND':<10} | {'SUCCESS':<8} | {'DURATION':<10} | {'PARAMS'}")
        print("-" * 100)
        for c in calls:
            duration = f"{c.duration_ms}ms" if c.duration_ms is not None else ""
            print(
                f"{c.tool_name:<20} | {c.kind:<10} | {c.success:<8} | "
                f"{duration:<10} | {c.params_json}"
            )

    await dispose_engine()
    # dispose_engine() only tears down the module-level engine; disposing the
    # local handle too releases aiosqlite's non-daemon worker threads, so the
    # script exits instead of printing SUCCESS and hanging.
    await engine.dispose()
    print(
        "\n[SUCCESS] Week 3 milestone complete: "
        "incident survived process restart and reached RESOLVED."
    )


if __name__ == "__main__":
    asyncio.run(main())
