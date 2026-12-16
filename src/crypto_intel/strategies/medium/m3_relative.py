"""M3 — a large coin cheap against BTC (strategy card: docs/strategy_cards/M3_relative.md).

At every daily close, for each coin of the point-in-time universe (BTC itself excluded), with
r = coin close / BTC close of the same day: z = (ln r - mean of ln r over ``window`` days) /
its standard deviation. Buy when z <= ``z_entry`` and BTC closes above its
``regime_window``-day average. Leave when z >= ``z_exit`` (back at the mean), z <=
``z_break`` (the relation broke), the close falls below the fixed protective exit (entry
close - ``stop_atr`` x ATR), after ``max_days`` days or when the coin leaves the universe.

Steps that need the ratio wait for that day's BTC candle; if it never comes, that day's
ratio steps are skipped (no entry, no ratio exit, no ratio update) while the protective,
time and universe exits still apply. Spot only, long/flat.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId
from crypto_intel.strategies.medium.m2_momentum import UniverseMonth

BTC = "BINANCE:BTCUSDT"


@dataclass(frozen=True)
class M3Params:
    window: int = 60
    z_entry: float = -2.0
    z_exit: float = 0.0
    z_break: float = -4.0
    atr_window: int = 14
    stop_atr: Decimal = Decimal(3)
    max_days: int = 30
    regime_window: int = 100
    warmup_bars: int = 100  # card: the first 100 days are warm-up only

    @property
    def warmup(self) -> int:
        return max(self.warmup_bars, self.window, self.atr_window + 1)


@dataclass
class _Coin:
    true_ranges: deque[Decimal]
    log_ratios: deque[float]
    last_close: Decimal | None = None
    seen: int = 0
    held_days: int | None = None  # None = flat
    stop: Decimal = Decimal(0)
    left_at: datetime | None = None  # no new entry on the day of an exit


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


@dataclass
class M3Relative:
    universe: Sequence[UniverseMonth] = ()
    params: M3Params = field(default_factory=M3Params)
    strategy_id: str = "m3-relative"
    version: str = "1"
    sleeve: SleeveId = SleeveId.MEDIUM
    _coins: dict[str, _Coin] = field(default_factory=dict[str, _Coin])
    _btc: deque[Decimal] = field(default_factory=deque[Decimal])
    _btc_time: datetime | None = None
    _waiting: list[Bar] = field(default_factory=list[Bar])

    def __post_init__(self) -> None:
        self.universe = sorted(self.universe, key=lambda u: u.start)
        self._btc = deque(maxlen=self.params.regime_window)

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
            inst, _Coin(deque(maxlen=p.atr_window), deque(maxlen=p.window))
        )

    def on_bar(self, bar: Bar) -> list[Signal]:
        t = bar.available_time
        self._waiting = [w for w in self._waiting if w.available_time == t]
        out: list[Signal] = []
        if bar.instrument == BTC:
            self._btc.append(bar.close)
            self._btc_time = t
        else:
            out += self._price_step(bar)
            self._waiting.append(bar)
        if self._btc_time == t:
            waiting, self._waiting = self._waiting, []
            out += [s for w in waiting for s in self._ratio_step(w)]
        return out

    def _price_step(self, bar: Bar) -> list[Signal]:
        """Steps in dollars, at once: ATR, and the protective, time and universe exits."""
        coin = self._coin(bar.instrument)
        tr = bar.high - bar.low
        if coin.last_close is not None:
            tr = max(tr, abs(bar.high - coin.last_close), abs(bar.low - coin.last_close))
        coin.true_ranges.append(tr)
        coin.last_close = bar.close
        coin.seen += 1
        if coin.held_days is None:
            return []
        coin.held_days += 1
        reason = (
            "proteção"
            if bar.close < coin.stop
            else "tempo"
            if coin.held_days >= self.params.max_days
            else "universo"
            if bar.instrument not in self.members(bar.available_time)
            else None
        )
        if reason is None:
            return []
        coin.held_days = None
        coin.left_at = bar.available_time
        return [self._signal(bar, Direction.FLAT, None, reason=reason)]

    def _z(self, coin: _Coin) -> float | None:
        values = list(coin.log_ratios)
        if len(values) < self.params.window:
            return None
        m = sum(values) / len(values)
        sd = math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))
        return None if sd == 0 else (values[-1] - m) / sd

    def _ratio_step(self, bar: Bar) -> list[Signal]:
        """Steps that need BTC's close of the same day: the ratio, its exits and entries."""
        p = self.params
        coin = self._coins[bar.instrument]
        coin.log_ratios.append(math.log(float(bar.close) / float(self._btc[-1])))
        z = self._z(coin)
        if z is None:
            return []
        if coin.held_days is not None:
            reason = "média" if z >= p.z_exit else "quebra" if z <= p.z_break else None
            if reason is None:
                return []
            coin.held_days = None
            coin.left_at = bar.available_time
            return [self._signal(bar, Direction.FLAT, None, reason=reason, z=z)]
        t = bar.available_time
        if (
            coin.left_at == t
            or coin.seen < p.warmup
            or z > p.z_entry
            or z <= p.z_break
            or bar.instrument not in self.members(t)
            or not self._regime_ok()
        ):
            return []
        stop = bar.close - p.stop_atr * _mean(coin.true_ranges)
        if stop <= 0:
            return []
        coin.held_days = 0
        coin.stop = stop
        return [self._signal(bar, Direction.LONG, stop, z=z)]

    def _regime_ok(self) -> bool:
        p = self.params
        return len(self._btc) >= p.regime_window and self._btc[-1] > _mean(self._btc)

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
            horizon=timedelta(days=self.params.max_days),
            valid_until=t + timedelta(days=1, hours=1),
            invalidation_price=stop,
            rationale={**why, "resize": 0.0},
        )
