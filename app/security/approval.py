"""Approval token management — Week 5 deliverable.

Provides validation and consumption of parameter-scoped approval tokens (§10.4, §17.2).
"""

import hashlib
import json
import secrets
import typing
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import crud


class ApprovalRequiredError(ValueError):
    """Raised when a mutating action is attempted without a valid approval token."""

    def __init__(
        self,
        tool: str,
        params: dict[str, typing.Any],
        message: str | None = None,
    ) -> None:
        msg = message or f"Write tool '{tool}' requires explicit human approval."
        super().__init__(msg)
        self.tool = tool
        self.params = params


def compute_params_hash(tool_name: str, params: dict[str, typing.Any]) -> str:
    """Compute a deterministic SHA-256 hash of a tool name and its sorted parameters."""
    serialized = json.dumps(params, sort_keys=True)
    hash_input = f"{tool_name}:{serialized}"
    return hashlib.sha256(hash_input.encode("utf-8")).hexdigest()


async def issue_token(
    session: AsyncSession,
    incident_id: str,
    tool_name: str,
    params: dict[str, typing.Any],
    expected_outcome: str | None = None,
) -> str:
    """Generate a single-use parameter-scoped approval token.

    Args:
        session: Async database session.
        incident_id: Associated incident ID.
        tool_name: The name of the write tool to approve.
        params: The exact execution parameters for the write tool.
        expected_outcome: Optional description of expected verification outcome.

    Returns:
        The generated cryptographic token string.
    """
    settings = get_settings()
    token = f"apr_{secrets.token_hex(16)}"
    params_hash = compute_params_hash(tool_name, params)

    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=settings.approval_ttl_seconds)

    await crud.create_approval(
        session=session,
        incident_id=incident_id,
        tool_name=tool_name,
        params_hash=params_hash,
        params_json=json.dumps(params),
        token=token,
        expires_at=expiry.isoformat(),
        expected_outcome=expected_outcome,
    )
    return token


async def validate_and_consume_token(
    session: AsyncSession,
    token: str,
    tool_name: str,
    params: dict[str, typing.Any],
) -> bool:
    """Validate and consume a token, ensuring single-use and param scopes.

    Args:
        session: Async database session.
        token: Unique approval token to consume.
        tool_name: The tool that is attempting execution.
        params: The arguments being passed to the tool.

    Returns:
        True if the token was successfully validated and approved, False otherwise.
    """
    approval = await crud.get_approval(session, token)
    if not approval:
        return False

    # Check if already decided (single-use constraint)
    if approval.decision is not None:
        return False

    # Check expiration
    now = datetime.now(UTC)
    expiry = datetime.fromisoformat(approval.expires_at)
    if now > expiry:
        approval.decision = "expired"
        approval.decided_at = now.isoformat()
        return False

    # Verify tool name and parameter hash (scope protection)
    expected_hash = compute_params_hash(tool_name, params)
    if approval.tool_name != tool_name or approval.params_hash != expected_hash:
        approval.decision = "invalid_scope"
        approval.decided_at = now.isoformat()
        return False

    # Approve and consume the token
    approval.decision = "approved"
    approval.decided_at = now.isoformat()
    return True


async def reject_token(session: AsyncSession, token: str) -> None:
    """Mark an approval token as explicitly rejected.

    Args:
        session: Async database session.
        token: Unique approval token.
    """
    approval = await crud.get_approval(session, token)
    if approval and approval.decision is None:
        now_str = datetime.now(UTC).isoformat()
        approval.decision = "rejected"
        approval.decided_at = now_str


async def authorize_execution(
    session: AsyncSession,
    token: str | None,
    tool_name: str,
    params: dict[str, typing.Any],
) -> None:
    """Authorize a write-tool execution, or raise (§1.3.2, §10.4).

    Separates the *decision* (a human approved this action) from *execution*
    (the action is being run now). ``validate_and_consume_token`` records the
    decision; this function is the gate the Executor passes through immediately
    before running a write tool.

    Enforces, in order: a token was supplied; it exists; it was approved rather
    than rejected or expired; it has not passed its TTL; it is scoped to exactly
    this tool and these parameters; and it has not already been used to execute
    a tool call.

    Args:
        session: Async database session.
        token: The approval token supplied by the caller, if any.
        tool_name: The write tool about to run.
        params: The exact parameters it will run with.

    Raises:
        ApprovalRequiredError: If any check fails. The message states which.
    """
    if not token:
        raise ApprovalRequiredError(tool_name, params)

    approval = await crud.get_approval(session, token)
    if approval is None:
        raise ApprovalRequiredError(
            tool_name, params, message=f"Unknown approval token for '{tool_name}'."
        )

    if approval.decision != "approved":
        raise ApprovalRequiredError(
            tool_name,
            params,
            message=(
                f"Approval token for '{tool_name}' is not approved "
                f"(decision={approval.decision!r})."
            ),
        )

    if datetime.now(UTC) > datetime.fromisoformat(approval.expires_at):
        raise ApprovalRequiredError(
            tool_name, params, message=f"Approval token for '{tool_name}' has expired."
        )

    expected_hash = compute_params_hash(tool_name, params)
    if approval.tool_name != tool_name or approval.params_hash != expected_hash:
        raise ApprovalRequiredError(
            tool_name,
            params,
            message=(
                f"Approval token was issued for '{approval.tool_name}' with different "
                f"parameters; it cannot authorize '{tool_name}' with these parameters."
            ),
        )

    if await crud.tool_call_exists_for_token(session, token):
        raise ApprovalRequiredError(
            tool_name,
            params,
            message=f"Approval token for '{tool_name}' has already been used to execute.",
        )
