"""Structured JSON logging with correlation IDs."""

from __future__ import annotations

import logging
import sys
import uuid
from typing import Any

import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars


def configure_logging(level: str = "INFO") -> None:
    """Configure structlog to emit one JSON object per line on stdout."""
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    # one INFO line per HTTP request is noise for the user; keep warnings and errors
    logging.getLogger("httpx").setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping()[level.upper()]
        ),
        # no fixed file: always print to the *current* sys.stdout (safe when it is swapped)
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )


def new_correlation_id() -> str:
    return uuid.uuid4().hex


def bind_correlation_id(correlation_id: str | None = None, **extra: Any) -> str:
    """Bind a correlation id (and extra fields) to every log line in this context."""
    cid = correlation_id or new_correlation_id()
    clear_contextvars()
    bind_contextvars(correlation_id=cid, **extra)
    return cid


def get_logger(name: str) -> Any:
    return structlog.get_logger(name)
