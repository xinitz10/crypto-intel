"""Ports: the interfaces that change between backtest, paper and live (ADR-0002).

Only three adapters differ by mode: ``Clock`` (core.clock), ``MarketDataSource`` and
``Broker`` (Fase 2, F2.06). Everything else is the same code in every mode.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Protocol

from crypto_intel.core.events import Bar, Event, OrderIntent


class MarketDataSource(Protocol):
    """Market events in non-decreasing ``available_time`` order.

    The event loop never delivers an event before the simulated clock reaches its
    ``available_time``; a source that breaks the order is rejected (fail closed).
    """

    def events(self) -> Iterator[Event]: ...


class Broker(Protocol):
    """Where orders go: SimBroker (backtest), PaperBroker, BinanceBroker (Fase 4).

    Every method returns the events it produced (OrderUpdate, Fill); the engine
    schedules them. A broker never decides *what* to trade.
    """

    def submit(self, intent: OrderIntent) -> list[Event]: ...

    def cancel(self, client_order_id: str, at: datetime) -> list[Event]: ...

    def on_bar(self, bar: Bar) -> list[Event]: ...
