"""Week 5 milestone verification — approval gate + write tool execution harness.

Demonstrates the full AWAITING_APPROVAL → EXECUTING_FIX → VERIFYING → RESOLVED
lifecycle driven by cryptographic parameter-scoped approval tokens.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Approval, Base, StateTransition, ToolCall
from app.db.session import dispose_engine, init_engine
from app.orchestrator.orchestrator import Orchestrator
from app.orchestrator.state_machine import IncidentState
from app.tools.docker_client import DockerClientWrapper
from app.tools.registry import create_registry


async def run_harness() -> None:
    print("[INFO] Starting Week 5 approval gate harness...")

    # 1. Initialize configuration and temporary database
    settings = get_settings()
    settings.db_path = settings.db_path.parent / f"week5_harness_{uuid.uuid4().hex[:8]}.db"

    engine = await init_engine(settings.db_path)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # 2. Create tools and registry with mock Docker client
    mock_docker_client = AsyncMock()
    mock_docker_client.restart_container.return_value = {
        "status": "restarted",
        "container_name": "target_backend-api",
    }
    mock_docker_client._validate_container_name = lambda name: None

    docker_client = DockerClientWrapper(
        base_url=settings.docker_base_url,
        managed_prefix="target_",
    )
    docker_client.client = mock_docker_client

    registry = create_registry(docker_client)

    # 3. Execute the full approval gate lifecycle
    async with AsyncSession(engine, expire_on_commit=False) as session:
        orchestrator = Orchestrator(session, registry)

        # Create investigation
        incident_id = await orchestrator.create_investigation(
            goal="backend service has crashed",
            context={"service": "backend-api"},
        )
        await orchestrator.start_investigation()

        # Propose a fix (generates token, transitions to AWAITING_APPROVAL)
        tool_name = "restart_container"
        params = {"container_name": "target_backend-api"}

        token = await orchestrator.propose_fix(
            tool_name=tool_name,
            params=params,
            blast_radius="Single container restart, minimal downtime.",
            rationale="Container target_backend-api exited with OOM code 137.",
        )
        await session.commit()

        assert orchestrator.current_state is not None
        print(f"[INFO] Incident proposed fix. State: {orchestrator.current_state.value}")
        print(f"[INFO] Generated Approval Token: {token}")

        # Approve using token (validates token, transitions to EXECUTING_FIX)
        await orchestrator.approve(approval_token=token)
        await session.commit()
        assert orchestrator.current_state is not None
        print(f"[INFO] Fix approved. State: {orchestrator.current_state.value}")

        # Execute write tool fix (runs write tool, transitions to VERIFYING)
        result = await orchestrator.execute_fix(
            tool_name=tool_name,
            params_dict=params,
            approval_token=token,
        )
        await session.commit()
        assert orchestrator.current_state is not None
        print(
            f"[INFO] Fix executed. Result: {result.success}. "
            f"State: {orchestrator.current_state.value}"
        )

        # Record verification passed (transitions to RESOLVED)
        await orchestrator.verify(
            passed=True,
            evidence=["target_backend-api is responding with 200 OK"],
        )
        await session.commit()
        assert orchestrator.current_state is not None
        print(f"[INFO] Verification passed. State: {orchestrator.current_state.value}")

    # 4. Dump audit records to console for inspection
    async with AsyncSession(engine) as session:
        # Check transitions
        transitions_stmt = (
            select(StateTransition)
            .where(StateTransition.incident_id == incident_id)
            .order_by(StateTransition.transitioned_at.asc())
        )
        transitions = (await session.execute(transitions_stmt)).scalars().all()

        print("\n[INFO] State transition audit trail:")
        for t in transitions:
            print(f"  {t.from_state or 'START'} -> {t.to_state} | Reason: {t.reason}")

        # Check tool calls
        tool_calls_stmt = (
            select(ToolCall)
            .where(ToolCall.incident_id == incident_id)
            .order_by(ToolCall.started_at.asc())
        )
        tool_calls = (await session.execute(tool_calls_stmt)).scalars().all()

        print("\n[INFO] Tool call execution log:")
        for tc in tool_calls:
            print(
                f"  {tc.id}: {tc.tool_name} (Kind: {tc.kind}) | "
                f"Success: {bool(tc.success)} | Token: {tc.approval_token}"
            )

        # Check approval record
        approval_stmt = select(Approval).where(Approval.incident_id == incident_id)
        approval_rec = (await session.execute(approval_stmt)).scalar_one()

        print("\n[INFO] Cryptographic Approval Token record:")
        print(f"  Token: {approval_rec.token}")
        print(f"  Tool name: {approval_rec.tool_name}")
        print(f"  Params Hash: {approval_rec.params_hash}")
        print(f"  Params JSON: {approval_rec.params_json}")
        print(f"  Decision: {approval_rec.decision}")
        print(f"  Decided At: {approval_rec.decided_at}")
        print(f"  Expires At: {approval_rec.expires_at}")

        # Assert correctness
        assert orchestrator.current_state == IncidentState.RESOLVED
        assert approval_rec.decision == "approved"
        assert approval_rec.decided_at is not None
        assert len(transitions) == 6
        assert len(tool_calls) == 1
        assert tool_calls[0].approval_token == token

    # 5. Cleanup database file
    await dispose_engine()
    # dispose_engine() only tears down the module-level engine; disposing the
    # local handle too releases aiosqlite's non-daemon worker threads, so the
    # script exits instead of printing SUCCESS and hanging.
    await engine.dispose()
    try:
        if settings.db_path.exists():
            settings.db_path.unlink()
    except Exception:
        pass

    print(
        "\n[SUCCESS] Week 5 milestone complete: "
        "write execution authorized and completed successfully."
    )


if __name__ == "__main__":
    asyncio.run(run_harness())
