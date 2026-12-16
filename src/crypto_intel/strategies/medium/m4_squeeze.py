"""M4 — uptrend while the crowd bets on a fall (strategy card: docs/strategy_cards/M4_squeeze.md).

At every daily close, for each coin of the point-in-time universe: buy when BTC closes above
its ``regime_window``-day average, the coin closes above its ``trend_window``-day average and
that average is higher than ``slope_lag`` days ago, and the mean of the funding published in
the last ``funding_days`` days is negative. Leave on a close below the trailing protective
exit (close - ``stop_atr`` x ATR, never lowered), below the trend average, when the mean
funding goes above ``exit_funding`` or when the coin leaves the universe.

Funding is information only, read point-in-time through a ``FundingSource``: only values
already published at the candle's close are used; a missing or stale value means no entry
(never a guess). Entries of a day wait for that day's BTC candle (the regime needs its close);
if it never arrives, those entries are dropped. Spot only, long/flat.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId
from crypto_intel.strategies.medium.m2_momentum import UniverseMonth

BTC = "BINANCE:BTCUSDT"


class FundingSource(Protocol):
    """Mean of the funding rates published in ``(at - window, at]`` (None when unknown)."""

    def funding_mean(self, instrument: str, at: datetime, window: timedelta) -> float | None: ...


@dataclass(frozen=True)
class M4Params:
    trend_window: int = 50
    slope_lag: int = 10
    funding_days: int = 3
    exit_funding: float = 0.0003  # +0.03% per 8 hours
    atr_window: int = 14
    stop_atr: Decimal = Decimal(3)
    regime_window: int = 100
    warmup_bars: int = 100  # card: the first 100 days are warm-up only

    @property
    def warmup(self) -> int:
        return max(self.warmup_bars, self.trend_window + self.slope_lag, self.atr_window + 1)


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
class M4Squeeze:
    funding: FundingSource
    universe: Sequence[UniverseMonth] = ()
    params: M4Params = field(default_factory=M4Params)
    strategy_id: str = "m4-squeeze"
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
            inst,
            _Coin(deque(maxlen=p.trend_window + p.slope_lag), deque(maxlen=p.atr_window)),
        )

    def on_bar(self, bar: Bar) -> list[Signal]:
        t = bar.available_time
        # entries of an earlier day whose BTC candle never came: dropped, never guessed
        self._waiting = [w for w in self._waiting if w.available_time == t]
        coin = self._coin(bar.instrument)
        prev = coin.closes[-1] if coin.closes else None
        tr = bar.high - bar.low
        if prev is not None:
            tr = max(tr, abs(bar.high - prev), abs(bar.low - prev))
        coin.true_ranges.append(tr)
        coin.closes.append(bar.close)
        coin.seen += 1
        out: list[Signal] = []
        if bar.instrument == BTC:
            self._btc.append(bar.close)
            self._btc_time = t
        if coin.held:
            out += self._manage(bar, coin)
        elif coin.seen >= self.params.warmup:
            self._waiting.append(bar)
        if self._btc_time == t:
            waiting, self._waiting = self._waiting, []
            out += [s for w in waiting for s in self._look_for_entry(w)]
        return out

    def _trend(self, coin: _Coin) -> Decimal:
        return _mean(list(coin.closes)[-self.params.trend_window :])

    def _manage(self, bar: Bar, coin: _Coin) -> list[Signal]:
        p = self.params
        t = bar.available_time
        reason: str | None = None
        if bar.close < coin.stop:
            reason = "proteção"
        elif bar.close < self._trend(coin):
            reason = "tendência"
        elif bar.instrument not in self.members(t):
            reason = "universo"
        else:
            funding = self.funding.funding_mean(bar.instrument, t, timedelta(days=p.funding_days))
            if funding is not None and funding > p.exit_funding:
                reason = "otimismo"
        if reason is not None:
            coin.held = False
            return [self._signal(bar, Direction.FLAT, None, reason=reason)]
        coin.stop = max(coin.stop, bar.close - p.stop_atr * _mean(coin.true_ranges))
        return []

    def _regime_ok(self) -> bool:
        p = self.params
        return len(self._btc) >= p.regime_window and self._btc[-1] > _mean(self._btc)

    def _look_for_entry(self, bar: Bar) -> list[Signal]:
        p = self.params
        coin = self._coins[bar.instrument]
        t = bar.available_time
        if coin.held or not self._regime_ok() or bar.instrument not in self.members(t):
            return []
        closes = list(coin.closes)
        if len(closes) < p.trend_window + p.slope_lag:
            return []
        trend_now = _mean(closes[-p.trend_window :])
        trend_before = _mean(closes[-p.trend_window - p.slope_lag : -p.slope_lag])
        if bar.close <= trend_now or trend_now <= trend_before:
            return []
        funding = self.funding.funding_mean(bar.instrument, t, timedelta(days=p.funding_days))
        if funding is None or funding >= 0:
            return []
        stop = bar.close - p.stop_atr * _mean(coin.true_ranges)
        if stop <= 0:
            return []
        coin.held = True
        coin.stop = stop
        return [self._signal(bar, Direction.LONG, stop, funding=funding)]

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
            horizon=timedelta(days=14),
            valid_until=t + timedelta(days=1, hours=1),
            invalidation_price=stop,
            rationale={**why, "resize": 0.0},
        )
