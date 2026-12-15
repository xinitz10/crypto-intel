"""T1 — system exerciser for the paper training (not an investment idea).

The real strategies (M1, C1) trade rarely, so two weeks of paper may pass with no order
at all and the order path (sizing -> risk -> order -> fill -> journal -> hourly check)
would go untested. T1 trades often on purpose: on every 1-hour close it holds the coin
while the close is above its short average and leaves when it falls below, with a stop
of k x ATR. It never had any statistical validation and is used only with paper money;
remove it from the training when the system is proven (Fellipe, 2026-12-15).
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
class T1Params:
    average_window: int = 12
    atr_window: int = 14
    stop_atr: float = 2.0
    vol_window: int = 48  # hourly returns used for the realized volatility

    @property
    def warmup(self) -> int:
        return max(self.average_window, self.atr_window + 1, self.vol_window + 1)


@dataclass
class _State:
    closes: deque[float]
    true_ranges: deque[float]
    history: deque[float]
    seen: int = 0
    in_trade: bool = False
    stop: float = 0.0


@dataclass
class T1Exercise:
    params: T1Params = field(default_factory=T1Params)
    strategy_id: str = "t1-exercise"
    version: str = "1"
    sleeve: SleeveId = SleeveId.SHORT
    _state: dict[str, _State] = field(default_factory=dict[str, _State])

    def _get(self, instrument: str) -> _State:
        p = self.params
        return self._state.setdefault(
            instrument,
            _State(
                deque(maxlen=p.average_window),
                deque(maxlen=p.atr_window),
                deque(maxlen=p.vol_window + 1),
            ),
        )

    def on_bar(self, bar: Bar) -> list[Signal]:
        p = self.params
        st = self._get(bar.instrument)
        close = float(bar.close)
        prev = st.closes[-1] if st.closes else None
        tr = float(bar.high - bar.low)
        if prev is not None:
            tr = max(tr, abs(float(bar.high) - prev), abs(float(bar.low) - prev))
        st.true_ranges.append(tr)
        st.closes.append(close)
        st.history.append(close)
        st.seen += 1
        if st.seen < p.warmup:
            return []
        average = sum(st.closes) / len(st.closes)
        atr = sum(st.true_ranges) / len(st.true_ranges)
        entered = False
        if not st.in_trade and close > average and atr > 0:
            st.in_trade, st.stop, entered = True, close - p.stop_atr * atr, True
        elif st.in_trade and (close < average or close < st.stop):
            st.in_trade = False
        return [self._signal(bar, st, atr, entered)]

    def _signal(self, bar: Bar, st: _State, atr: float, entered: bool) -> Signal:
        long = st.in_trade and st.stop > 0
        rets = [math.log(b / a) for a, b in pairwise(st.history) if a > 0 and b > 0]
        vol = 0.0
        if len(rets) > 1:
            mean = sum(rets) / len(rets)
            per_bar = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
            vol = per_bar * math.sqrt(365 * 24)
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
            horizon=timedelta(hours=self.params.average_window),
            valid_until=bar.available_time + timedelta(hours=2),
            invalidation_price=Decimal(repr(round(st.stop, 8))) if long else None,
            rationale={
                "atr": atr,
                "vol": vol,
                "entry": float(entered),
                "stop": st.stop,
                "resize": float(entered),
            },
        )
