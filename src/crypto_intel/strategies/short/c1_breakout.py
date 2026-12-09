"""C1 — volatility breakout (strategy card: docs/strategy_cards/C1_breakout.md).

Per instrument, at every 4-hour close: enter LONG when a squeeze (narrow Bollinger
bands on the previous bar) breaks upwards with high volume, buyers dominating the
taker flow and the price above its long average. While in the trade the stop only
rises (highest close - k x ATR); leave on a close below it or after a maximum number
of bars. Indicators are floats (research features); prices on the Signal are Decimal.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from itertools import pairwise

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId


@dataclass(frozen=True)
class C1Params:
    band_window: int = 20
    squeeze_lookback: int = 120
    squeeze_pct: float = 0.20
    breakout_window: int = 20
    volume_mult: float = 1.5
    taker_share: float = 0.55
    regime_window: int = 180
    atr_window: int = 14
    stop_atr: float = 2.0
    trail_atr: float = 3.0
    max_bars: int = 30

    @property
    def warmup(self) -> int:
        return max(
            self.regime_window,
            self.band_window + self.squeeze_lookback,
            self.breakout_window + 1,
            self.atr_window + 1,
        )


@dataclass
class _State:
    closes: deque[float]
    highs: deque[float]
    volumes: deque[float]
    widths: deque[float]
    true_ranges: deque[float]
    seen: int = 0
    in_trade: bool = False
    bars_held: int = 0
    highest: float = 0.0
    stop: float = 0.0


def _width(closes: list[float]) -> float:
    n = len(closes)
    mean = sum(closes) / n
    sd = math.sqrt(sum((c - mean) ** 2 for c in closes) / n)
    return 4 * sd / mean if mean else 0.0


@dataclass
class C1Breakout:
    params: C1Params = field(default_factory=C1Params)
    strategy_id: str = "c1-breakout"
    version: str = "1"
    sleeve: SleeveId = SleeveId.SHORT
    _state: dict[str, _State] = field(default_factory=dict[str, _State])

    def _get(self, instrument: str) -> _State:
        p = self.params
        size = max(p.regime_window, p.band_window)
        return self._state.setdefault(
            instrument,
            _State(
                deque(maxlen=size),
                deque(maxlen=p.breakout_window),
                deque(maxlen=p.breakout_window),
                deque(maxlen=p.squeeze_lookback),
                deque(maxlen=p.atr_window),
            ),
        )

    def _entry(self, st: _State, bar: Bar) -> bool:
        """Conditions 1-5 of the card, using only bars before this one plus this close."""
        p = self.params
        close, volume = float(bar.close), float(bar.volume)
        prev_width = st.widths[-1]
        squeeze = sum(1 for w in st.widths if w <= prev_width) <= p.squeeze_pct * len(st.widths)
        breakout = close > max(st.highs)
        loud = volume >= p.volume_mult * (sum(st.volumes) / len(st.volumes))
        taker = bar.taker_buy_volume
        buyers = taker is not None and volume > 0 and float(taker) / volume > p.taker_share
        closes = [*st.closes, close][-p.regime_window :]
        regime = close > sum(closes) / len(closes)
        return squeeze and breakout and loud and buyers and regime

    def on_bar(self, bar: Bar) -> list[Signal]:
        p = self.params
        st = self._get(bar.instrument)
        close = float(bar.close)
        prev = st.closes[-1] if st.closes else None
        tr = float(bar.high - bar.low)
        if prev is not None:
            tr = max(tr, abs(float(bar.high) - prev), abs(float(bar.low) - prev))
        st.true_ranges.append(tr)
        st.seen += 1
        ready = st.seen >= p.warmup and len(st.widths) == p.squeeze_lookback
        entered = False
        if ready and not st.in_trade and self._entry(st, bar):
            atr = sum(st.true_ranges) / len(st.true_ranges)
            st.in_trade, st.bars_held, st.highest = True, 0, close
            st.stop = close - p.stop_atr * atr
            entered = True
        elif st.in_trade:
            atr = sum(st.true_ranges) / len(st.true_ranges)
            st.bars_held += 1
            st.highest = max(st.highest, close)
            st.stop = max(st.stop, st.highest - p.trail_atr * atr)
            if close < st.stop or st.bars_held >= p.max_bars:
                st.in_trade = False
        st.closes.append(close)
        st.highs.append(float(bar.high))
        st.volumes.append(float(bar.volume))
        if len(st.closes) >= p.band_window:
            st.widths.append(_width(list(st.closes)[-p.band_window :]))
        if not ready:
            return []
        long = st.in_trade and st.stop > 0
        return [self._signal(bar, long, st, entered)]

    def _signal(self, bar: Bar, long: bool, st: _State, entered: bool) -> Signal:
        atr = sum(st.true_ranges) / len(st.true_ranges)
        vol = 0.0
        closes = list(st.closes)[-31:]
        if len(closes) > 2:
            rets = [math.log(b / a) for a, b in pairwise(closes)]
            mean = sum(rets) / len(rets)
            per_bar = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
            vol = per_bar * math.sqrt(365 * 6)
        return Signal(
            event_id=f"signal:{self.strategy_id}:{bar.instrument}:{bar.open_time:%Y%m%d%H%M}",
            event_time=bar.available_time,
            available_time=bar.available_time,
            correlation_id=f"{self.strategy_id}:{bar.instrument}:{bar.open_time:%Y%m%d%H}",
            causation_id=bar.event_id,
            sleeve=self.sleeve,
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            instrument=bar.instrument,
            direction=Direction.LONG if long else Direction.FLAT,
            strength=1.0 if long else 0.0,
            confidence=1.0 if long else 0.0,
            horizon=timedelta(hours=4 * self.params.max_bars),
            valid_until=bar.available_time + timedelta(hours=5),
            invalidation_price=Decimal(repr(round(st.stop, 8))) if long else None,
            rationale={
                "atr": atr,
                "vol": vol,
                "entry": float(entered),
                "stop": st.stop,
                "resize": float(entered),  # size once at entry; the trailing stop only exits
            },
        )
