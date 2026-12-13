"""Idempotency-Key support for mutating endpoints (§7.4).

Agent clients retry. Without idempotency, a retried ``POST /incidents`` opens a
second investigation into the same problem, and a retried approve could attempt
a second execution. The approval gate already makes the second execution
harmless (the token is single-use), but returning the original response is the
correct behaviour rather than an error.

Scope is deliberately small: an in-process store with a TTL, matching the
single-node, in-process design of the rest of v1 (§5.2). A multi-process
deployment would move this to the database or Redis alongside the worker split
described in §24.
"""

from __future__ import annotations

import time
import typing

from fastapi import Header, HTTPException, status

# key -> (stored_at, status_code, response_body)
_STORE: dict[str, tuple[float, int, dict[str, typing.Any]]] = {}

IDEMPOTENCY_TTL_SECONDS = 24 * 60 * 60
MAX_KEY_LENGTH = 255


def _purge_expired(now: float) -> None:
    """Drop entries past their TTL."""
    expired = [
        key
        for key, (stored_at, _, _) in _STORE.items()
        if now - stored_at > IDEMPOTENCY_TTL_SECONDS
    ]
    for key in expired:
        del _STORE[key]


def remember(key: str, status_code: int, body: dict[str, typing.Any]) -> None:
    """Record the response produced for an idempotency key.

    Args:
        key: The client-supplied Idempotency-Key.
        status_code: Status code that was returned.
        body: Response body that was returned.
    """
    now = time.time()
    _purge_expired(now)
    _STORE[key] = (now, status_code, body)


def recall(key: str) -> tuple[int, dict[str, typing.Any]] | None:
    """Return the response previously produced for a key, if any.

    Args:
        key: The client-supplied Idempotency-Key.

    Returns:
        The stored (status_code, body), or None if unseen or expired.
    """
    now = time.time()
    _purge_expired(now)
    entry = _STORE.get(key)
    if entry is None:
        return None
    _stored_at, status_code, body = entry
    return status_code, body


def reset() -> None:
    """Clear the store. Test-support only."""
    _STORE.clear()


async def idempotency_key(
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> str | None:
    """Validate and return the request's Idempotency-Key header.

    Args:
        idempotency_key: Raw header value, if supplied.

    Returns:
        The validated key, or None when the client did not send one.

    Raises:
        HTTPException: If the key is present but malformed.
    """
    if idempotency_key is None:
        return None

    key = idempotency_key.strip()
    if not key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key must not be empty.",
        )
    if len(key) > MAX_KEY_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Idempotency-Key must be at most {MAX_KEY_LENGTH} characters.",
        )
    return key
