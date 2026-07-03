"""Liveness and readiness health-check endpoints (§7.1).

``/healthz`` — always 200 if the process is alive (no dependency checks).
``/readyz``  — 200 only if all critical dependencies are reachable; 503 otherwise.

Both return a typed ``HealthResponse`` Pydantic model.
"""

from __future__ import annotations

from fastapi import APIRouter, Response
from pydantic import BaseModel

from app import __version__
from app.db.session import check_connection
from app.observability.logging import get_logger

router = APIRouter(tags=["health"])
logger = get_logger(__name__)


class HealthResponse(BaseModel):
    """Health-check response shape, shared by /healthz and /readyz."""

    status: str  # "ok" | "degraded" | "unavailable"
    version: str
    checks: dict[str, bool]


@router.get("/healthz", response_model=HealthResponse)
async def liveness() -> HealthResponse:
    """Liveness probe — returns 200 if the process is alive.

    Cheap, no dependency checks. Suitable for container HEALTHCHECK
    and Kubernetes liveness probes.
    """
    logger.debug("health.liveness_check")
    return HealthResponse(status="ok", version=__version__, checks={})


@router.get(
    "/readyz",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse}},
)
async def readiness(response: Response) -> HealthResponse:
    """Readiness probe — returns 200 only if all dependencies are reachable.

    Returns 503 with a ``degraded`` or ``unavailable`` status if any check fails.
    Currently checks: database connectivity.
    """
    db_ok = await check_connection()

    checks = {"database": db_ok}
    all_ok = all(checks.values())

    if not all_ok:
        response.status_code = 503

    status = "ok" if all_ok else "degraded"

    logger.info("health.readiness_check", status=status, checks=checks)
    return HealthResponse(status=status, version=__version__, checks=checks)
