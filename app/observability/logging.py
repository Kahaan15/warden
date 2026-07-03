"""Structured logging configuration — structlog from commit 1 (§15, §26).

JSON output in production (machine-parseable, Loki-ready).
Pretty console output in development (human-readable).
Correlation via contextvars: ``incident_id`` and ``tool_call_id`` are
automatically attached to every log line within an investigation lifecycle (§15.2).

Usage::

    from app.observability.logging import setup_logging, get_logger

    # At startup (once):
    setup_logging(Environment.PRODUCTION, "INFO")

    # Anywhere in application code:
    logger = get_logger(__name__)
    logger.info("tool_call.completed", tool="list_containers", duration_ms=42)
    #  → never: logger.info(f"Tool {name} finished in {ms}ms")  # §15.1 violation
"""

from __future__ import annotations

import logging
import typing

import structlog

from app.config import Environment


def setup_logging(env: Environment, log_level: str) -> None:
    """Configure structlog + stdlib logging integration.

    Must be called exactly once, during app lifespan startup.
    Subsequent calls are safe but will reconfigure the root logger.

    Args:
        env: Controls renderer — JSON in production, console in development.
        log_level: Python log-level name (DEBUG, INFO, WARNING, ERROR, CRITICAL).
    """
    # Shared processors applied to every log event
    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]

    if env == Environment.PRODUCTION:
        renderer: structlog.types.Processor = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer()

    # Configure structlog itself
    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    # Bridge stdlib logging → structlog's formatter so uvicorn, sqlalchemy,
    # and any other stdlib-based library also produces structured output.
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )

    handler = logging.StreamHandler()
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))

    # Tame uvicorn's loggers — let them propagate through our handler
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a named, context-bound structlog logger.

    Args:
        name: Logger name, typically ``__name__`` of the calling module.
    """
    return typing.cast("structlog.stdlib.BoundLogger", structlog.get_logger(name))


def bind_incident_context(incident_id: str) -> None:
    """Bind ``incident_id`` to structlog contextvars for the current async task.

    All subsequent log calls in this task will carry ``incident_id`` automatically
    without the caller passing it each time (§15.2).
    """
    structlog.contextvars.bind_contextvars(incident_id=incident_id)


def bind_tool_call_context(tool_call_id: str) -> None:
    """Bind ``tool_call_id`` to structlog contextvars for the current tool execution."""
    structlog.contextvars.bind_contextvars(tool_call_id=tool_call_id)


def clear_context() -> None:
    """Clear all bound contextvars. Call at the end of a request/task lifecycle."""
    structlog.contextvars.clear_contextvars()
