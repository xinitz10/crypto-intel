"""Clock port and implementations.

This is the only module allowed to read the wall clock (enforced by ruff banned-api).
All timestamps are timezone-aware UTC.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable


class NaiveDatetimeError(ValueError):
    """Raised when a naive or non-UTC datetime is used where UTC is required."""


def ensure_utc(ts: datetime) -> datetime:
    """Return ``ts`` if it is timezone-aware UTC, otherwise raise."""
    if ts.tzinfo is None or ts.utcoffset() != timedelta(0):
        raise NaiveDatetimeError(f"expected timezone-aware UTC datetime, got {ts!r}")
    return ts


@runtime_checkable
class Clock(Protocol):
    """Source of the current time. Real in paper/live, simulated in backtest."""

    def now(self) -> datetime:
        """Current time as timezone-aware UTC."""
        ...


class SystemClock:
    """Wall-clock time (paper/live)."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class SimulatedClock:
    """Deterministic clock driven by the backtest event loop. Time never goes backwards."""

    def __init__(self, start: datetime) -> None:
        self._now = ensure_utc(start)

    def now(self) -> datetime:
        return self._now

    def advance_to(self, ts: datetime) -> None:
        ts = ensure_utc(ts)
        if ts < self._now:
            raise ValueError(
                f"clock cannot go backwards: {ts.isoformat()} < {self._now.isoformat()}"
            )
        self._now = ts
