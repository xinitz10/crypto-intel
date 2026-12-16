"""M2 — cross-sectional momentum (strategy card: docs/strategy_cards/M2_momentum.md).

Among the coins of the point-in-time universe, buy the ``top_n`` with the best
risk-adjusted return of the last ``lookback`` days, swap them once a week (keeping a coin
while it stays in the top ``keep_rank``) and stay in cash while BTC is below its
``regime_window``-day average. A trailing exit (close - k x ATR, never lowered) protects
each position every day.

Bars arrive one at a time, ordered by (available_time, instrument), so one day of the
whole universe arrives as a contiguous batch. The strategy decides when the batch is
complete (every coin it follows that traded the day before has its bar); if a coin's bar
never comes, the decision is taken on the first bar of the next day, never earlier.

Signals are emitted only when something changes (enter, exit): a vetoed entry is never
retried later at a worse moment.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId

DAY = timedelta(days=1)
SUNDAY = 6  # the daily candle that opens on Sunday closes at Monday 00:00 UTC


@dataclass(frozen=True)
class M2Params:
    lookback: int = 28
    top_n: int = 3
    keep_rank: int = 5
    regime_window: int = 100
    atr_window: int = 20
    atr_mult: Decimal = Decimal(3)
    regime_instrument: str = "BINANCE:BTCUSDT"

    @property
    def warmup(self) -> int:
        return max(self.lookback + 1, self.regime_window, self.atr_window + 1)

    def __post_init__(self) -> None:
        if not 0 < self.top_n <= self.keep_rank:
            raise ValueError("top_n must be positive and at most keep_rank")
        if self.lookback < 2:
            raise ValueError("lookback must be at least 2 days")


@dataclass(frozen=True)
class UniverseMonth:
    """Coins of the universe from ``start`` on (point-in-time: known at ``start``)."""

    start: datetime
    instruments: frozenset[str]


@dataclass
class _Coin:
    closes: deque[Decimal]
    true_ranges: deque[Decimal]
    last_open: datetime | None = None


@dataclass
class M2Momentum:
    universe: Sequence[UniverseMonth] = ()
    params: M2Params = field(default_factory=M2Params)
    strategy_id: str = "m2-momentum"
    version: str = "1"
    sleeve: SleeveId = SleeveId.MEDIUM
    _coins: dict[str, _Coin] = field(default_factory=dict[str, _Coin])
    _held: dict[str, Decimal] = field(default_factory=dict[str, Decimal])  # coin -> exit price
    _batch: datetime | None = None
    _received: set[str] = field(default_factory=set[str])
    _expected: set[str] = field(default_factory=set[str])
    _done: bool = True

    def __post_init__(self) -> None:
        self.universe = sorted(self.universe, key=lambda u: u.start)

    # -- engine entry point ----------------------------------------------------------

    def on_bar(self, bar: Bar) -> list[Signal]:
        out: list[Signal] = []
        if bar.open_time != self._batch:
            if not self._done and self._batch is not None:
                out += self._decide(self._batch, bar)  # a coin never arrived: decide now
            self._start_batch(bar.open_time)
        self._update(bar)
        self._received.add(bar.instrument)
        if not self._done and self._expected <= self._received:
            out += self._decide(bar.open_time, bar)
        return out

    # -- state -----------------------------------------------------------------------

    def members(self, at: datetime) -> frozenset[str]:
        """Universe in force at ``at`` (the latest month that started at or before it)."""
        current: frozenset[str] = frozenset()
        for month in self.universe:
            if month.start <= at:
                current = month.instruments
            else:
                break
        return current

    def _followed(self, at: datetime) -> set[str]:
        return set(self.members(at)) | set(self._held) | {self.params.regime_instrument}

    def _start_batch(self, open_time: datetime) -> None:
        self._batch = open_time
        self._received = set()
        self._done = False
        prev = open_time - DAY
        self._expected = {
            i
            for i in self._followed(open_time + DAY)
            if i in self._coins and self._coins[i].last_open == prev
        }

    def _update(self, bar: Bar) -> None:
        size = max(self.params.warmup, self.params.lookback + 1)
        coin = self._coins.setdefault(
            bar.instrument, _Coin(deque(maxlen=size), deque(maxlen=self.params.atr_window))
        )
        prev = coin.closes[-1] if coin.closes else None
        tr = bar.high - bar.low
        if prev is not None:
            tr = max(tr, abs(bar.high - prev), abs(bar.low - prev))
        coin.true_ranges.append(tr)
        coin.closes.append(bar.close)
        coin.last_open = bar.open_time

    # -- decisions -------------------------------------------------------------------

    def _atr(self, coin: _Coin) -> Decimal:
        return sum(coin.true_ranges, Decimal(0)) / len(coin.true_ranges)

    def _regime_on(self, day: datetime) -> bool:
        btc = self._coins.get(self.params.regime_instrument)
        n = self.params.regime_window
        if btc is None or btc.last_open != day or len(btc.closes) < n:
            return False  # no (fresh) BTC data: fail closed, stay in cash
        closes = list(btc.closes)[-n:]
        return closes[-1] > sum(closes, Decimal(0)) / n

    def score(self, instrument: str, day: datetime) -> float | None:
        """Return of the last ``lookback`` days over their daily volatility."""
        coin = self._coins.get(instrument)
        n = self.params.lookback
        if coin is None or coin.last_open != day or len(coin.closes) < n + 1:
            return None
        closes = [float(c) for c in list(coin.closes)[-(n + 1) :]]
        rets = [math.log(b / a) for a, b in pairwise(closes)]
        mean = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
        if sd == 0:
            return None
        return math.log(closes[-1] / closes[0]) / sd

    def _decide(self, day: datetime, trigger: Bar) -> list[Signal]:
        self._done = True
        out: list[Signal] = []
        regime = self._regime_on(day)
        # 1. daily: trailing exits and the regime
        for inst in sorted(self._held):
            coin = self._coins[inst]
            if coin.last_open != day:
                continue  # no bar today: keep the position, check tomorrow
            close = coin.closes[-1]
            stop = max(self._held[inst], close - self.params.atr_mult * self._atr(coin))
            self._held[inst] = stop
            if not regime:
                out.append(self._exit(inst, trigger, "regime"))
            elif close < stop:
                out.append(self._exit(inst, trigger, "stop"))
        # 2. weekly: rebalance on the close of the Sunday candle
        if not regime or day.weekday() != SUNDAY:
            return out
        universe = self.members(day + DAY)
        scored = sorted(
            ((s, i) for i in universe if (s := self.score(i, day)) is not None),
            key=lambda x: (-x[0], x[1]),
        )
        ranked = [i for _, i in scored]
        keep = {i for i in self._held if i in ranked[: self.params.keep_rank]}
        for inst in sorted(set(self._held) - keep):
            out.append(self._exit(inst, trigger, "ranking"))
        for s, inst in scored:
            if len(keep) >= self.params.top_n:
                break
            if inst in keep or s <= 0:
                continue
            signal = self._enter(inst, trigger, s, ranked.index(inst) + 1)
            if signal is not None:
                keep.add(inst)
                out.append(signal)
        return out

    def _signal(
        self,
        inst: str,
        trigger: Bar,
        direction: Direction,
        stop: Decimal | None,
        **why: float | str,
    ) -> Signal:
        t = trigger.available_time
        return Signal(
            event_id=f"signal:{self.strategy_id}:{inst}:{t:%Y%m%d%H%M%S}:{direction.value}",
            event_time=t,
            available_time=t,
            correlation_id=f"{self.strategy_id}:{inst}:{t:%Y%m%d}",
            causation_id=trigger.event_id,
            sleeve=self.sleeve,
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            instrument=inst,
            direction=direction,
            strength=1.0,
            confidence=1.0,
            horizon=timedelta(days=7),
            valid_until=t + timedelta(days=1, hours=1),
            invalidation_price=stop,
            rationale={**why, "resize": 0.0},  # size once at entry
        )

    def _enter(self, inst: str, trigger: Bar, score: float, rank: int) -> Signal | None:
        coin = self._coins[inst]
        stop = coin.closes[-1] - self.params.atr_mult * self._atr(coin)
        if stop <= 0:
            return None
        self._held[inst] = stop
        return self._signal(inst, trigger, Direction.LONG, stop, score=score, rank=float(rank))

    def _exit(self, inst: str, trigger: Bar, reason: str) -> Signal:
        del self._held[inst]
        return self._signal(inst, trigger, Direction.FLAT, None, reason=reason)
