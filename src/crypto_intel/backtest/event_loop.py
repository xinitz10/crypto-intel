"""Deterministic event loop for backtests (F2.02, F2.03).

Events are processed in the order ``(available_time, priority, seq)``:

* ``available_time``: nothing is handled before the moment it could be known;
* ``priority``: at the same instant market data comes before signals, signals before
  targets, and so on down to fills;
* ``seq``: insertion order, the final tie-breaker, so the same inputs always give
  exactly the same sequence. ``log_hash()`` fingerprints that sequence.

Before handling an event the simulated clock is moved to its ``available_time``; a
handler may emit new events, which can never be dated before the current time.
"""

from __future__ import annotations

import hashlib
import heapq
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum

from crypto_intel.core.clock import SimulatedClock, ensure_utc
from crypto_intel.core.events import (
    Bar,
    Event,
    Fill,
    OrderIntent,
    OrderUpdate,
    RiskDecision,
    Signal,
    TargetPosition,
)
from crypto_intel.core.ports import MarketDataSource


class Priority(IntEnum):
    MARKET_DATA = 0
    SIGNAL = 20
    TARGET = 30
    RISK = 40
    ORDER = 50
    EXECUTION = 60
    OTHER = 100


DEFAULT_PRIORITIES: dict[type[Event], Priority] = {
    Bar: Priority.MARKET_DATA,
    Signal: Priority.SIGNAL,
    TargetPosition: Priority.TARGET,
    RiskDecision: Priority.RISK,
    OrderIntent: Priority.ORDER,
    OrderUpdate: Priority.EXECUTION,
    Fill: Priority.EXECUTION,
}

Handler = Callable[[Event], Iterable[Event] | None]


class LookaheadError(RuntimeError):
    """An event would be handled before it was known, or a source is out of order."""


@dataclass(order=True)
class _Entry:
    available_time: datetime
    priority: int
    seq: int
    event: Event = field(compare=False)
    source: Iterator[Event] | None = field(compare=False, default=None)


class EventLoop:
    def __init__(self, clock: SimulatedClock) -> None:
        self.clock = clock
        self._queue: list[_Entry] = []
        self._seq = 0
        self._handlers: list[tuple[type[Event], Handler]] = []
        self.log: list[str] = []

    def subscribe(self, event_type: type[Event], handler: Handler) -> None:
        """Call ``handler`` for every event of this type (subclasses included)."""
        self._handlers.append((event_type, handler))

    def add_source(self, source: MarketDataSource) -> None:
        iterator = source.events()
        self._push_next(iterator, previous=None)

    def schedule(self, event: Event) -> None:
        now = self.clock.now()
        if event.available_time < now:
            raise LookaheadError(
                f"{type(event).__name__} {event.event_id} is dated "
                f"{event.available_time.isoformat()}, before now {now.isoformat()}"
            )
        self._push(event, source=None)

    def run(self, until: datetime | None = None) -> int:
        """Handle events up to ``until`` (inclusive; everything when None). Returns count."""
        limit = ensure_utc(until) if until is not None else None
        handled = 0
        while self._queue and (limit is None or self._queue[0].available_time <= limit):
            entry = heapq.heappop(self._queue)
            if entry.source is not None:
                self._push_next(entry.source, previous=entry.event)
            self.clock.advance_to(entry.available_time)
            self._dispatch(entry.event)
            handled += 1
        if limit is not None and limit > self.clock.now():
            self.clock.advance_to(limit)
        return handled

    def log_hash(self) -> str:
        return hashlib.sha256("\n".join(self.log).encode("utf-8")).hexdigest()

    def _dispatch(self, event: Event) -> None:
        self.log.append(
            f"{event.available_time.isoformat()}|{type(event).__name__}|{event.event_id}"
        )
        for event_type, handler in self._handlers:
            if isinstance(event, event_type):
                for produced in handler(event) or ():
                    self.schedule(produced)

    def _push(self, event: Event, source: Iterator[Event] | None) -> None:
        priority = int(DEFAULT_PRIORITIES.get(type(event), Priority.OTHER))
        heapq.heappush(
            self._queue, _Entry(event.available_time, priority, self._seq, event, source)
        )
        self._seq += 1

    def _push_next(self, iterator: Iterator[Event], previous: Event | None) -> None:
        nxt = next(iterator, None)
        if nxt is None:
            return
        if previous is not None and nxt.available_time < previous.available_time:
            raise LookaheadError(
                f"source out of order: {nxt.event_id} ({nxt.available_time.isoformat()}) "
                f"after {previous.event_id} ({previous.available_time.isoformat()})"
            )
        if nxt.available_time < self.clock.now():
            raise LookaheadError(f"source event {nxt.event_id} is in the past")
        self._push(nxt, source=iterator)
