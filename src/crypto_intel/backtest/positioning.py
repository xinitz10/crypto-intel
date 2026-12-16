"""Point-in-time futures positioning (open interest, funding) read from the stored archives.

Implements the ``Positioning`` source of strategy C2 for backtests. Values come from
``ci data metrics`` / ``ci data funding`` (or ``ci data posicionamento``) and are looked up
by ``available_time``: at a moment ``at`` only the last value already published is seen.
A value older than the staleness limit counts as missing (``None``), so a hole in the
archive never becomes a stale reading.

Spot pairs map to their USD-M perpetual by the exact name or a pack name (``1000PEPEUSDT``
for ``PEPEUSDT``), using the first candidate that has stored data. Open interest is the
number of contracts: its 24-hour change does not move with the price, unlike its USD value.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.core.market import instrument_id
from crypto_intel.data.connectors.binance_futures import PACK_PREFIXES, QUOTE
from crypto_intel.data.ingest.binance_vision import (
    USDM_EXCHANGE,
    load_funding,
    load_metrics,
    normalized_dataset_dir,
)
from crypto_intel.data.storage import data_dir

OI_MAX_AGE = timedelta(hours=1)  # open interest is published every 5 minutes
FUNDING_MAX_AGE = timedelta(hours=9)  # funding every 8 hours (some contracts every 4)
CACHE_COINS = 16  # open interest series kept in memory at once (~7 MB each for 4 years)


def perp_candidates(spot_instrument: str) -> list[str]:
    """USD-M symbols that may follow a spot instrument, in the order they are tried."""
    symbol = spot_instrument.split(":", 1)[-1].upper()
    if not symbol.endswith(QUOTE) or symbol == QUOTE:
        return []
    base = symbol[: -len(QUOTE)]
    return [f"{prefix}{base}{QUOTE}" for prefix, _ in PACK_PREFIXES]


class _Series:
    """Sorted (available_time, value) pairs with an as-of lookup."""

    def __init__(self, df: pl.DataFrame, column: str) -> None:
        clean = (
            df.select("available_time", column).drop_nulls().sort("available_time")
            if not df.is_empty()
            else pl.DataFrame(
                schema={"available_time": pl.Datetime("us", "UTC"), column: pl.Float64}
            )
        )
        self.times: pl.Series = clean["available_time"]
        self.values: pl.Series = clean[column]

    def as_of(self, at: datetime, max_age: timedelta) -> float | None:
        idx = int(self.times.search_sorted(at, side="right")) - 1
        if idx < 0:
            return None
        published: datetime = self.times[idx]
        if at - published > max_age:
            return None
        return float(self.values[idx])

    def mean_since(self, at: datetime, window: timedelta, max_age: timedelta) -> float | None:
        """Mean of the values published in ``(at - window, at]``; None when the newest one is
        older than ``max_age`` (a hole in the archive)."""
        end = int(self.times.search_sorted(at, side="right"))
        start = int(self.times.search_sorted(at - window, side="right"))
        if end <= start:
            return None
        newest: datetime = self.times[end - 1]
        if at - newest > max_age:
            return None
        mean = self.values.slice(start, end - start).mean()
        return None if mean is None else float(mean)  # pyright: ignore[reportArgumentType]


class StoredPositioning:
    """Positioning from the normalized archives under ``root`` (default: the data folder)."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root or data_dir()
        self._perp: dict[str, str | None] = {}
        self._oi: OrderedDict[str, _Series] = OrderedDict()
        self._funding: dict[str, _Series] = {}

    def perpetual(self, spot_instrument: str) -> str | None:
        """The USD-M symbol with stored open interest for a spot instrument, if any."""
        if spot_instrument not in self._perp:
            found: str | None = None
            for symbol in perp_candidates(spot_instrument):
                folder = normalized_dataset_dir(
                    self._root, "metrics", instrument_id(USDM_EXCHANGE, symbol)
                )
                if any(folder.glob("*.parquet")):
                    found = symbol
                    break
            self._perp[spot_instrument] = found
        return self._perp[spot_instrument]

    def open_interest(self, instrument: str, at: datetime) -> float | None:
        symbol = self.perpetual(instrument)
        if symbol is None:
            return None
        series = self._oi.get(symbol)
        if series is None:
            series = _Series(load_metrics(symbol, self._root), "open_interest")
            self._oi[symbol] = series
            if len(self._oi) > CACHE_COINS:
                self._oi.popitem(last=False)
        else:
            self._oi.move_to_end(symbol)
        return series.as_of(at, OI_MAX_AGE)

    def funding(self, instrument: str, at: datetime) -> float | None:
        symbol = self.perpetual(instrument)
        if symbol is None:
            return None
        return self._funding_series(symbol).as_of(at, FUNDING_MAX_AGE)

    def funding_mean(self, instrument: str, at: datetime, window: timedelta) -> float | None:
        """Mean funding published in ``(at - window, at]`` (strategy M4)."""
        symbol = self.perpetual(instrument)
        if symbol is None:
            return None
        return self._funding_series(symbol).mean_since(at, window, FUNDING_MAX_AGE)

    def _funding_series(self, symbol: str) -> _Series:
        if symbol not in self._funding:
            self._funding[symbol] = _Series(load_funding(symbol, self._root), "funding_rate")
        return self._funding[symbol]
