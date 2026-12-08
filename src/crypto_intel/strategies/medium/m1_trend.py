"""M1 — time-series trend following (strategy card: docs/strategy_cards/M1_trend.md).

Per instrument, at every daily close: trend score = mean of sign(return) over the
lookbacks; score > 0 -> LONG, else FLAT. The reference stop is close - k x ATR and the
annualised realised volatility goes in the rationale for volatility targeting.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId

DAYS_PER_YEAR = 365.0


@dataclass(frozen=True)
class M1Params:
    lookbacks: tuple[int, ...] = (20, 60, 120)
    atr_window: int = 20
    atr_mult: Decimal = Decimal(3)
    vol_window: int = 30

    @property
    def warmup(self) -> int:
        return max(*self.lookbacks, self.atr_window, self.vol_window) + 1


@dataclass
class _History:
    closes: deque[Decimal]
    true_ranges: deque[Decimal]
    last_close: Decimal | None = None


@dataclass
class M1Trend:
    params: M1Params = field(default_factory=M1Params)
    strategy_id: str = "m1-trend"
    version: str = "1"
    sleeve: SleeveId = SleeveId.MEDIUM
    _hist: dict[str, _History] = field(default_factory=dict[str, _History])

    def _history(self, instrument: str) -> _History:
        size = self.params.warmup
        return self._hist.setdefault(
            instrument, _History(deque(maxlen=size), deque(maxlen=self.params.atr_window))
        )

    def on_bar(self, bar: Bar) -> list[Signal]:
        h = self._history(bar.instrument)
        prev = h.last_close
        tr = bar.high - bar.low
        if prev is not None:
            tr = max(tr, abs(bar.high - prev), abs(bar.low - prev))
        h.true_ranges.append(tr)
        h.closes.append(bar.close)
        h.last_close = bar.close
        if len(h.closes) < self.params.warmup:
            return []
        closes = list(h.closes)
        signs = [1 if closes[-1] > closes[-1 - n] else -1 for n in self.params.lookbacks]
        score = sum(signs) / len(signs)
        atr = sum(h.true_ranges, Decimal(0)) / len(h.true_ranges)
        rets = [
            math.log(float(closes[i]) / float(closes[i - 1]))
            for i in range(len(closes) - self.params.vol_window, len(closes))
        ]
        mean = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1) * DAYS_PER_YEAR)
        stop = bar.close - self.params.atr_mult * atr
        long = score > 0 and stop > 0
        return [
            Signal(
                event_id=f"signal:{self.strategy_id}:{bar.instrument}:{bar.open_time:%Y%m%d%H%M}",
                event_time=bar.available_time,
                available_time=bar.available_time,
                correlation_id=f"{self.strategy_id}:{bar.instrument}:{bar.open_time:%Y%m%d}",
                causation_id=bar.event_id,
                sleeve=self.sleeve,
                strategy_id=self.strategy_id,
                strategy_version=self.version,
                instrument=bar.instrument,
                direction=Direction.LONG if long else Direction.FLAT,
                strength=abs(score),
                confidence=abs(score),
                horizon=timedelta(days=self.params.lookbacks[0]),
                valid_until=bar.available_time + timedelta(days=1, hours=1),
                invalidation_price=stop if long else None,
                rationale={"score": score, "atr": float(atr), "vol": vol},
            )
        ]
