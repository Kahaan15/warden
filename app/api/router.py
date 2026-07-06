"""Top-level API router — aggregates all sub-routers.

One place to see every route prefix in the system.
Keep this file thin: it assembles routers, it doesn't define handlers.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.approvals import router as approvals_router
from app.api.health import router as health_router
from app.api.incidents import router as incidents_router

api_router = APIRouter()

# ── Week 1: health endpoints ────────────────────────────────
api_router.include_router(health_router)

# ── Week 3+: incident lifecycle ──
api_router.include_router(incidents_router, prefix="/incidents", tags=["incidents"])


# ── Week 5+: approval gate ──
api_router.include_router(approvals_router, tags=["approvals"])
