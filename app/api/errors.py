"""RFC 7807 problem-details error shape (§7.4).

Every error response uses one documented shape rather than ad hoc bodies, so a
client — including an agent client — can branch on ``type`` instead of parsing
prose. FastAPI's default ``{"detail": ...}`` is translated here rather than at
each call site, so handlers stay thin.
"""

from __future__ import annotations

import typing

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.observability.logging import get_logger

logger = get_logger(__name__)

# Starlette renamed this constant; support both so the dependency pin can
# stay loose without emitting a deprecation warning on every 422.
HTTP_422: int = (
    getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", None) or status.HTTP_422_UNPROCESSABLE_ENTITY
)

PROBLEM_CONTENT_TYPE = "application/problem+json"

# Stable, documented problem types. Clients branch on these, not on prose.
_TYPE_BY_STATUS: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "about:blank#bad-request",
    status.HTTP_401_UNAUTHORIZED: "about:blank#unauthorized",
    status.HTTP_404_NOT_FOUND: "about:blank#not-found",
    status.HTTP_409_CONFLICT: "about:blank#state-conflict",
    HTTP_422: "about:blank#validation-error",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "about:blank#internal-error",
    status.HTTP_503_SERVICE_UNAVAILABLE: "about:blank#unavailable",
}

_TITLE_BY_STATUS: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "Bad Request",
    status.HTTP_401_UNAUTHORIZED: "Unauthorized",
    status.HTTP_404_NOT_FOUND: "Not Found",
    status.HTTP_409_CONFLICT: "State Conflict",
    HTTP_422: "Validation Error",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "Internal Server Error",
    status.HTTP_503_SERVICE_UNAVAILABLE: "Service Unavailable",
}


def problem_response(
    status_code: int,
    detail: str,
    instance: str | None = None,
    **extra: typing.Any,
) -> JSONResponse:
    """Build an RFC 7807 problem-details response.

    Args:
        status_code: HTTP status to return.
        detail: Human-readable explanation specific to this occurrence.
        instance: URI of the specific resource the problem relates to.
        **extra: Additional problem-specific members.

    Returns:
        A JSONResponse carrying the problem-details media type.
    """
    body: dict[str, typing.Any] = {
        "type": _TYPE_BY_STATUS.get(status_code, "about:blank"),
        "title": _TITLE_BY_STATUS.get(status_code, "Error"),
        "status": status_code,
        "detail": detail,
    }
    if instance:
        body["instance"] = instance
    body.update(extra)

    return JSONResponse(status_code=status_code, content=body, media_type=PROBLEM_CONTENT_TYPE)


def register_error_handlers(app: FastAPI) -> None:
    """Install handlers translating framework errors into problem details.

    Args:
        app: The FastAPI application to install handlers on.
    """

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return problem_response(exc.status_code, str(exc.detail), instance=str(request.url.path))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return problem_response(
            HTTP_422,
            "Request body or parameters failed validation.",
            instance=str(request.url.path),
            errors=[
                {"loc": list(err.get("loc", ())), "msg": err.get("msg", "")} for err in exc.errors()
            ],
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Every caught exception at a system boundary is logged before being
        # translated into a typed error response (§20).
        logger.error(
            "api.unhandled_exception",
            path=str(request.url.path),
            error=str(exc),
            error_type=type(exc).__name__,
        )
        return problem_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "An unexpected error occurred.",
            instance=str(request.url.path),
        )
