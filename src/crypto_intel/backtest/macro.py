"""Point-in-time stablecoin supply and MVRV read from the stored tables (source of M5).

Values come from ``ci data stablecoins`` (DefiLlama) and ``ci data blockchain`` (Coin
Metrics) and are looked up by ``available_time``: at a moment ``at`` only values already
available are seen. A latest value older than ``MAX_AGE`` counts as missing (``None``), so a
hole in the data never becomes a stale reading.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.data.ingest.liquidity import load_stablecoin_supply
from crypto_intel.data.ingest.onchain import load_onchain

MAX_AGE = timedelta(days=3)  # card M5: stablecoins or MVRV older than 3 days = missing
MVRV_METRIC = "CapMVRVCur"
MVRV_DAYS = 365
QUOTE = "USDT"


@dataclass
class _Daily:
    """Daily values with their availability, sorted by day, plus an as-of index."""

    events: list[datetime]
    avail: list[datetime]
    values: list[float]
    by_avail: list[datetime]  # availability sorted
    latest_event: list[int]  # index (in day order) of the newest day among the first k available

    @classmethod
    def of(cls, df: pl.DataFrame, column: str) -> _Daily:
        df = df.sort("event_time")
        events = df["event_time"].to_list()
        avail = df["available_time"].to_list()
        values = [float(v) for v in df[column].to_list()]
        order = sorted(range(len(events)), key=lambda i: avail[i])
        latest: list[int] = []
        best = -1
        for i in order:
            best = max(best, i)
            latest.append(best)
        return cls(events, avail, values, [avail[i] for i in order], latest)

    def latest(self, at: datetime) -> int | None:
        k = bisect_right(self.by_avail, at)
        if k == 0:
            return None
        i = self.latest_event[k - 1]
        return None if at - self.avail[i] > MAX_AGE else i

    def value_on(self, day: datetime, at: datetime) -> float | None:
        j = bisect_left(self.events, day)
        if j < len(self.events) and self.events[j] == day and self.avail[j] <= at:
            return self.values[j]
        return None


class StoredMacro:
    def __init__(self, root: Path | None = None) -> None:
        stable = load_stablecoin_supply(root)
        self._stable = _Daily.of(stable, "usd_pegged")
        onchain = load_onchain(root).filter(pl.col("metric") == MVRV_METRIC)
        self._mvrv = {
            str(asset): _Daily.of(part, "value")
            for (asset,), part in onchain.partition_by("asset", as_dict=True).items()
        }
        self._cache: dict[tuple[str, datetime], tuple[float, list[float]] | None] = {}

    @property
    def has_data(self) -> bool:
        return bool(self._stable.events) and bool(self._mvrv)

    def stablecoin_change(self, at: datetime, days: int) -> float | None:
        s = self._stable
        i = s.latest(at)
        if i is None:
            return None
        before = s.value_on(s.events[i] - timedelta(days=days), at)
        if before is None or before <= 0:
            return None
        return s.values[i] / before - 1

    def mvrv_window(self, instrument: str, at: datetime) -> tuple[float, list[float]] | None:
        key = (instrument, at)
        if key not in self._cache:
            self._cache[key] = self._window(instrument, at)
        return self._cache[key]

    def _window(self, instrument: str, at: datetime) -> tuple[float, list[float]] | None:
        symbol = instrument.split(":", 1)[-1].upper()
        if not symbol.endswith(QUOTE):
            return None
        series = self._mvrv.get(symbol[: -len(QUOTE)].lower())
        if series is None:
            return None
        i = series.latest(at)
        if i is None:
            return None
        first = bisect_right(series.events, series.events[i] - timedelta(days=MVRV_DAYS))
        history = [series.values[j] for j in range(first, i + 1) if series.avail[j] <= at]
        if len(history) < MVRV_DAYS:
            return None  # card M5: 365 days of MVRV warm-up
        return series.values[i], history
