"""C2 — mean reversion after a leverage flush (strategy card: docs/strategy_cards/C2_reversion.md).

At every 4-hour close, for each coin of the point-in-time universe: buy when the close is
``z_entry`` standard deviations below its ``window``-candle average, the perpetual's open
interest fell at least ``oi_drop`` in the last 24 hours, the last published funding is at
most ``max_funding`` and the candle closed up. Leave on the first close above the average,
below the protective exit (candle low - ``stop_atr`` x ATR) or after ``max_bars`` candles.

Futures data (open interest, funding) is information only, read point-in-time through a
``Positioning`` source: only values already published at the candle's close are used, and
a missing or stale value means no signal (never a guess). Spot only, long/flat.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId
from crypto_intel.strategies.medium.m2_momentum import UniverseMonth

DAY = timedelta(days=1)


class Positioning(Protocol):
    """Point-in-time futures data per spot instrument (None when unknown or stale)."""

    def open_interest(self, instrument: str, at: datetime) -> float | None: ...

    def funding(self, instrument: str, at: datetime) -> float | None: ...


@dataclass(frozen=True)
class C2Params:
    window: int = 20
    z_entry: float = 2.5
    oi_drop: float = 0.05
    max_funding: float = 0.0
    atr_window: int = 14
    stop_atr: Decimal = Decimal(1)
    max_bars: int = 12
    warmup_bars: int = 180  # 30 days of 4-hour candles (card: warm-up only)

    @property
    def warmup(self) -> int:
        return max(self.warmup_bars, self.window + 1, self.atr_window + 1)


@dataclass
class _Coin:
    closes: deque[Decimal]
    true_ranges: deque[Decimal]
    seen: int = 0
    held_bars: int | None = None  # None = flat
    stop: Decimal = Decimal(0)


@dataclass
class C2Reversion:
    positioning: Positioning
    universe: Sequence[UniverseMonth] = ()
    params: C2Params = field(default_factory=C2Params)
    strategy_id: str = "c2-reversion"
    version: str = "1"
    sleeve: SleeveId = SleeveId.SHORT
    _coins: dict[str, _Coin] = field(default_factory=dict[str, _Coin])

    def __post_init__(self) -> None:
        self.universe = sorted(self.universe, key=lambda u: u.start)

    def members(self, at: datetime) -> frozenset[str]:
        current: frozenset[str] = frozenset()
        for month in self.universe:
            if month.start <= at:
                current = month.instruments
            else:
                break
        return current

    def _coin(self, inst: str) -> _Coin:
        p = self.params
        return self._coins.setdefault(
            inst, _Coin(deque(maxlen=p.window), deque(maxlen=p.atr_window))
        )

    def on_bar(self, bar: Bar) -> list[Signal]:
        coin = self._coin(bar.instrument)
        prev = coin.closes[-1] if coin.closes else None
        tr = bar.high - bar.low
        if prev is not None:
            tr = max(tr, abs(bar.high - prev), abs(bar.low - prev))
        coin.true_ranges.append(tr)
        coin.closes.append(bar.close)
        coin.seen += 1
        if coin.seen < self.params.warmup:
            return []
        mean = sum(coin.closes, Decimal(0)) / len(coin.closes)
        if coin.held_bars is not None:
            return self._manage(bar, coin, coin.held_bars + 1, mean)
        return self._look_for_entry(bar, coin, mean)

    def _manage(self, bar: Bar, coin: _Coin, held: int, mean: Decimal) -> list[Signal]:
        coin.held_bars = held
        reason = (
            "média"
            if bar.close > mean
            else "proteção"
            if bar.close < coin.stop
            else "tempo"
            if held >= self.params.max_bars
            else None
        )
        if reason is None:
            return []
        coin.held_bars = None
        return [self._signal(bar, Direction.FLAT, None, reason=reason)]

    def _look_for_entry(self, bar: Bar, coin: _Coin, mean: Decimal) -> list[Signal]:
        p = self.params
        if bar.instrument not in self.members(bar.available_time) or bar.close <= bar.open:
            return []
        closes = [float(c) for c in coin.closes]
        m = float(mean)
        sd = math.sqrt(sum((c - m) ** 2 for c in closes) / (len(closes) - 1))
        if sd == 0:
            return []
        z = (closes[-1] - m) / sd
        if z > -p.z_entry:
            return []
        flush = self._flush(bar.instrument, bar.available_time)
        if flush is None:
            return []
        drop, funding = flush
        atr = sum(coin.true_ranges, Decimal(0)) / len(coin.true_ranges)
        stop = bar.low - p.stop_atr * atr
        if stop <= 0:
            return []
        coin.held_bars = 0
        coin.stop = stop
        return [self._signal(bar, Direction.LONG, stop, z=z, oi_drop=drop, funding=funding)]

    def _flush(self, instrument: str, t: datetime) -> tuple[float, float] | None:
        """(open interest drop in 24 h, funding) when both show a leverage flush at ``t``;
        None otherwise, including when a value is not published (never a guess)."""
        p = self.params
        oi_now = self.positioning.open_interest(instrument, t)
        oi_before = self.positioning.open_interest(instrument, t - DAY)
        funding = self.positioning.funding(instrument, t)
        if oi_now is None or oi_before is None or funding is None or oi_before <= 0:
            return None
        drop = 1 - oi_now / oi_before
        if drop < p.oi_drop or funding > p.max_funding:
            return None
        return drop, funding

    def _signal(
        self, bar: Bar, direction: Direction, stop: Decimal | None, **why: float | str
    ) -> Signal:
        t = bar.available_time
        return Signal(
            event_id=f"signal:{self.strategy_id}:{bar.instrument}:{t:%Y%m%d%H%M}:{direction.value}",
            event_time=t,
            available_time=t,
            correlation_id=f"{self.strategy_id}:{bar.instrument}:{bar.open_time:%Y%m%d%H}",
            causation_id=bar.event_id,
            sleeve=self.sleeve,
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            instrument=bar.instrument,
            direction=direction,
            strength=1.0,
            confidence=1.0,
            horizon=timedelta(hours=4 * self.params.max_bars),
            valid_until=t + timedelta(hours=5),
            invalidation_price=stop,
            rationale={**why, "resize": 0.0},
        )
