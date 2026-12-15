"""T1 trades often on purpose: it exercises the order path of the paper training."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

from crypto_intel.core.events import Bar, Direction
from crypto_intel.core.market import BarInterval
from crypto_intel.strategies.short.t1_exercise import T1Exercise, T1Params

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def bar(i: int, price: float) -> Bar:
    p = Decimal(str(round(price, 2)))
    open_time = T0 + timedelta(hours=i)
    close_time = open_time + timedelta(hours=1)
    return Bar(
        event_id=f"bar:BINANCE:BTCUSDT:1h:{i}",
        event_time=close_time,
        available_time=close_time,
        instrument="BINANCE:BTCUSDT",
        interval=BarInterval.H1,
        open_time=open_time,
        open=p,
        high=p * Decimal("1.002"),
        low=p * Decimal("0.998"),
        close=p,
        volume=Decimal(10),
        quote_volume=p * 10,
        trades=100,
    )


def test_enters_and_leaves_many_times_in_two_weeks() -> None:
    strat = T1Exercise()
    # a 30-hour wave: the close crosses its 12-hour average up and down every cycle
    prices = [40_000 * (1 + 0.02 * ((i % 30) / 15 - 1) ** 2) for i in range(24 * 14)]
    signals = [s for i, p in enumerate(prices) for s in strat.on_bar(bar(i, p))]
    directions = [s.direction for s in signals]
    entries = sum(1 for a, b in pairwise(directions) if a is Direction.FLAT and b is Direction.LONG)
    assert entries >= 8  # several trades a week, unlike M1/C1
    assert len(signals) == len(prices) - T1Params().warmup + 1
    longs = [s for s in signals if s.direction is Direction.LONG]
    assert all(s.invalidation_price is not None and s.invalidation_price < 50_000 for s in longs)
    assert all(isinstance(s.rationale["vol"], float) and s.rationale["vol"] > 0 for s in longs)


def test_silent_during_warmup() -> None:
    strat = T1Exercise()
    out = [strat.on_bar(bar(i, 40_000)) for i in range(T1Params().warmup - 1)]
    assert out == [[]] * (T1Params().warmup - 1)
