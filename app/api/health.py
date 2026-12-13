"""Liveness and readiness health-check endpoints (§7.1).

``/healthz`` — always 200 if the process is alive (no dependency checks).
``/readyz``  — 200 only if all critical dependencies are reachable; 503 otherwise.

Both return a typed ``HealthResponse`` Pydantic model.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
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


async def _docker_reachable(request: Request) -> bool:
    """Report whether the Docker API is actually reachable.

    Warden without Docker cannot run a single tool, so it is a critical
    dependency, not an optional one. The audit found ``/readyz`` returning
    ``200 ok`` from a container whose every tool call failed with "permission
    denied" — a false green that the README's own verification step would have
    reassured an operator with.

    Args:
        request: The incoming request, carrying app state.

    Returns:
        True if the Docker daemon answers, False otherwise.
    """
    client = getattr(request.app.state, "docker_client", None)
    if client is None:
        return False
    try:
        if client.client is None:
            await client.connect()
        await client.client.version()
    except Exception as e:
        logger.warning("health.docker_unreachable", error=str(e))
        return False
    return True


@router.get(
    "/readyz",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse}},
)
async def readiness(request: Request, response: Response) -> HealthResponse:
    """Readiness probe — returns 200 only if all dependencies are reachable.

    Returns 503 with a ``degraded`` status if any check fails. Checks the
    database and the Docker API, both of which Warden requires to do its job.
    """
    checks = {
        "database": await check_connection(),
        "docker": await _docker_reachable(request),
    }
    all_ok = all(checks.values())

    if not all_ok:
        response.status_code = 503

    status = "ok" if all_ok else "degraded"

    logger.info("health.readiness_check", status=status, checks=checks)
    return HealthResponse(status=status, version=__version__, checks=checks)
