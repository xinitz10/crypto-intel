"""M5 — trend with new money coming in and no euphoria (card: docs/strategy_cards/M5_liquidity.md).

At every daily close, for BTC and ETH separately: buy when the close is above its
``trend_window``-day average, the total stablecoin supply grew over ``stable_days`` days and
the coin's MVRV is below the ``entry_pct`` percentile of its last 365 days. Leave on a close
below the trailing protective exit (close - ``stop_atr`` x ATR, never lowered), below the
trend average, when the stablecoin supply shrank over ``stable_days`` days, or when the MVRV
is above the ``exit_pct`` percentile.

Stablecoin supply and MVRV are read point-in-time through a ``MacroSource``: only values
already available at the candle's close; missing or stale values mean no entry and no exit by
that rule (never a guess). Spot only, long/flat.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId


class MacroSource(Protocol):
    def stablecoin_change(self, at: datetime, days: int) -> float | None:
        """Relative change of the stablecoin supply over ``days`` days, as known at ``at``."""
        ...

    def mvrv_window(self, instrument: str, at: datetime) -> tuple[float, list[float]] | None:
        """Latest MVRV known at ``at`` and the values of the 365 days up to it."""
        ...


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolated percentile (0-100), the usual definition."""
    ordered = sorted(values)
    if not ordered:
        raise ValueError("sem valores")
    pos = (len(ordered) - 1) * pct / 100
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


FIRST_ENTRY = datetime(2022, 3, 1, tzinfo=UTC)


@dataclass(frozen=True)
class M5Params:
    trend_window: int = 50
    stable_days: int = 30
    entry_pct: float = 80.0
    exit_pct: float = 95.0
    atr_window: int = 14
    stop_atr: Decimal = Decimal(3)
    warmup_bars: int = 100  # card: 100 days of price warm-up
    # card: buys only from 2022-03 on (the first year of MVRV is warm-up, even when the
    # source published the older history all at once in early 2021)
    first_entry: datetime | None = FIRST_ENTRY

    @property
    def warmup(self) -> int:
        return max(self.warmup_bars, self.trend_window, self.atr_window + 1)


@dataclass
class _Coin:
    closes: deque[Decimal]
    true_ranges: deque[Decimal]
    seen: int = 0
    held: bool = False
    stop: Decimal = Decimal(0)


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


@dataclass
class M5Liquidity:
    macro: MacroSource
    params: M5Params = field(default_factory=M5Params)
    strategy_id: str = "m5-liquidity"
    version: str = "1"
    sleeve: SleeveId = SleeveId.MEDIUM
    _coins: dict[str, _Coin] = field(default_factory=dict[str, _Coin])

    def _coin(self, inst: str) -> _Coin:
        p = self.params
        return self._coins.setdefault(
            inst, _Coin(deque(maxlen=p.trend_window), deque(maxlen=p.atr_window))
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
        if coin.held:
            return self._manage(bar, coin)
        if coin.seen >= self.params.warmup:
            return self._look_for_entry(bar, coin)
        return []

    def _mvrv_band(self, bar: Bar) -> tuple[float, float, float] | None:
        window = self.macro.mvrv_window(bar.instrument, bar.available_time)
        if window is None:
            return None
        latest, history = window
        p = self.params
        return latest, percentile(history, p.entry_pct), percentile(history, p.exit_pct)

    def _manage(self, bar: Bar, coin: _Coin) -> list[Signal]:
        p = self.params
        t = bar.available_time
        reason: str | None = None
        if bar.close < coin.stop:
            reason = "proteção"
        elif bar.close < _mean(coin.closes):
            reason = "tendência"
        else:
            change = self.macro.stablecoin_change(t, p.stable_days)
            band = self._mvrv_band(bar)
            if change is not None and change < 0:
                reason = "dinheiro saindo"
            elif band is not None and band[0] > band[2]:
                reason = "euforia"
        if reason is not None:
            coin.held = False
            return [self._signal(bar, Direction.FLAT, None, reason=reason)]
        coin.stop = max(coin.stop, bar.close - p.stop_atr * _mean(coin.true_ranges))
        return []

    def _look_for_entry(self, bar: Bar, coin: _Coin) -> list[Signal]:
        p = self.params
        if p.first_entry is not None and bar.available_time < p.first_entry:
            return []
        if bar.close <= _mean(coin.closes):
            return []
        change = self.macro.stablecoin_change(bar.available_time, p.stable_days)
        if change is None or change <= 0:
            return []
        band = self._mvrv_band(bar)
        if band is None or band[0] >= band[1]:
            return []
        stop = bar.close - p.stop_atr * _mean(coin.true_ranges)
        if stop <= 0:
            return []
        coin.held = True
        coin.stop = stop
        return [
            self._signal(
                bar, Direction.LONG, stop, stablecoins=change, mvrv=band[0], mvrv_cap=band[1]
            )
        ]

    def _signal(
        self, bar: Bar, direction: Direction, stop: Decimal | None, **why: float | str
    ) -> Signal:
        t = bar.available_time
        return Signal(
            event_id=f"signal:{self.strategy_id}:{bar.instrument}:{t:%Y%m%d%H%M}:{direction.value}",
            event_time=t,
            available_time=t,
            correlation_id=f"{self.strategy_id}:{bar.instrument}:{bar.open_time:%Y%m%d}",
            causation_id=bar.event_id,
            sleeve=self.sleeve,
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            instrument=bar.instrument,
            direction=direction,
            strength=1.0,
            confidence=1.0,
            horizon=timedelta(days=30),
            valid_until=t + timedelta(days=1, hours=1),
            invalidation_price=stop,
            rationale={**why, "resize": 0.0},
        )
