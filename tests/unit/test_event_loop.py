"""Deterministic event loop (F2.02) and point-in-time delivery (F2.03)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from crypto_intel.backtest.event_loop import EventLoop, LookaheadError
from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.events import Bar, Direction, Event, Signal, SleeveId
from crypto_intel.core.market import BarInterval

T0 = datetime(2026, 1, 1, tzinfo=UTC)
H = timedelta(hours=1)


def bar(symbol: str, hour: int, delay_s: int = 2) -> Bar:
    open_time = T0 + hour * H
    return Bar(
        event_id=f"bar:{symbol}:{hour}",
        event_time=open_time + H,
        available_time=open_time + H + timedelta(seconds=delay_s),
        instrument=f"BINANCE:{symbol}",
        interval=BarInterval.H1,
        open_time=open_time,
        open=Decimal(100),
        high=Decimal(101),
        low=Decimal(99),
        close=Decimal(100),
        volume=Decimal(1),
        quote_volume=Decimal(100),
        trades=1,
    )


class ListSource:
    def __init__(self, events: Sequence[Event]) -> None:
        self._events = list(events)

    def events(self) -> Iterator[Event]:
        return iter(self._events)


def signal_for(b: Bar) -> Signal:
    return Signal(
        event_id=f"sig:{b.event_id}",
        event_time=b.available_time,
        available_time=b.available_time,
        causation_id=b.event_id,
        sleeve=SleeveId.SHORT,
        strategy_id="test",
        strategy_version="1",
        instrument=b.instrument,
        direction=Direction.LONG,
        strength=1.0,
        confidence=1.0,
        horizon=H,
        valid_until=b.available_time + H,
    )


def build(sources: Sequence[Sequence[Event]]) -> tuple[EventLoop, list[str]]:
    clock = SimulatedClock(T0)
    loop = EventLoop(clock)
    seen: list[str] = []

    def on_bar(event: Event) -> Iterable[Event]:
        assert isinstance(event, Bar)
        seen.append(event.event_id)
        return [signal_for(event)] if event.instrument.endswith("BTCUSDT") else []

    def on_signal(event: Event) -> None:
        assert clock.now() == event.available_time
        seen.append(event.event_id)

    loop.subscribe(Bar, on_bar)
    loop.subscribe(Signal, on_signal)
    for events in sources:
        loop.add_source(ListSource(events))
    return loop, seen


def test_orders_by_time_then_priority_then_insertion() -> None:
    btc = [bar("BTCUSDT", h) for h in range(3)]
    eth = [bar("ETHUSDT", h) for h in range(3)]
    loop, seen = build([btc, eth])
    assert loop.run() == 9  # 6 bars + 3 signals
    # at each instant: both bars (market data first, in source order), then the signal
    assert seen[:3] == ["bar:BTCUSDT:0", "bar:ETHUSDT:0", "sig:bar:BTCUSDT:0"]
    assert seen[-1] == "sig:bar:BTCUSDT:2"
    assert loop.clock.now() == T0 + 3 * H + timedelta(seconds=2)


def test_same_input_same_hash() -> None:
    def run() -> str:
        loop, _ = build(
            [[bar("BTCUSDT", h) for h in range(5)], [bar("ETHUSDT", h) for h in range(5)]]
        )
        loop.run()
        return loop.log_hash()

    assert run() == run()
    loop, _ = build([[bar("ETHUSDT", h) for h in range(5)], [bar("BTCUSDT", h) for h in range(5)]])
    loop.run()
    assert loop.log_hash() != run()  # a different order is detected


def test_run_until_stops_and_resumes() -> None:
    loop, seen = build([[bar("ETHUSDT", h) for h in range(5)]])
    assert loop.run(until=T0 + 2 * H + timedelta(seconds=2)) == 2
    assert loop.clock.now() == T0 + 2 * H + timedelta(seconds=2)
    assert loop.run(until=T0 + 2 * H + timedelta(seconds=30)) == 0
    assert loop.clock.now() == T0 + 2 * H + timedelta(seconds=30)
    assert loop.run() == 3
    assert len(seen) == 5


def test_source_out_of_order_fails_closed() -> None:
    loop, _ = build([[bar("BTCUSDT", 2), bar("BTCUSDT", 1)]])
    with pytest.raises(LookaheadError, match="out of order"):
        loop.run()


def test_handler_cannot_emit_into_the_past() -> None:
    clock = SimulatedClock(T0)
    loop = EventLoop(clock)

    def backdated(event: Event) -> list[Event]:
        old = bar("BTCUSDT", 0)
        assert event.available_time > old.available_time
        return [old]

    loop.subscribe(Bar, backdated)
    loop.add_source(ListSource([bar("BTCUSDT", 5)]))
    with pytest.raises(LookaheadError, match="before now"):
        loop.run()


def test_source_starting_in_the_past_is_rejected() -> None:
    loop = EventLoop(SimulatedClock(T0 + 10 * H))
    with pytest.raises(LookaheadError, match="in the past"):
        loop.add_source(ListSource([bar("BTCUSDT", 0)]))


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.lists(st.tuples(st.integers(0, 48), st.integers(0, 120)), max_size=15),
        min_size=1,
        max_size=4,
    )
)
def test_never_delivered_before_available_time(spec: list[list[tuple[int, int]]]) -> None:
    sources: list[list[Event]] = []
    for i, items in enumerate(spec):
        events: list[Event] = [bar(f"S{i}USDT", h, d) for h, d in items]
        sources.append(sorted(events, key=lambda e: e.available_time))
    clock = SimulatedClock(T0)
    loop = EventLoop(clock)
    times: list[datetime] = []

    def check(event: Event) -> None:
        assert clock.now() >= event.available_time
        times.append(event.available_time)

    loop.subscribe(Bar, check)
    for events in sources:
        loop.add_source(ListSource(events))
    assert loop.run() == sum(len(s) for s in sources)
    assert times == sorted(times)
