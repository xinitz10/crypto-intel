"""Historical market data for backtests (F2.03): stored bars replayed as ``Bar`` events."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import ensure_utc
from crypto_intel.core.events import Bar
from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.binance_vision import load_bars


class MissingDataError(LookupError):
    """An instrument has no stored bars in the requested window (fail closed)."""


def _dec(value: float) -> Decimal:
    # repr of a float is the shortest string that round-trips: 90000.01 -> "90000.01"
    return Decimal(repr(value))


class HistoricalBarSource:
    """Bars with ``start <= open_time < end``, ordered by (available_time, instrument)."""

    def __init__(
        self,
        instruments: list[str],
        interval: BarInterval,
        start: datetime,
        end: datetime,
        root: Path | None = None,
    ) -> None:
        self.instruments = instruments
        self.interval = interval
        self.start = ensure_utc(start)
        self.end = ensure_utc(end)
        self.root = root

    def frame(self) -> pl.DataFrame:
        parts: list[pl.DataFrame] = []
        for inst in self.instruments:
            stored = load_bars(inst, self.interval, self.root)
            bars = stored
            if bars.height:
                bars = bars.filter(
                    (pl.col("open_time") >= self.start) & (pl.col("open_time") < self.end)
                )
            if not bars.height:
                have = (
                    f"os dados guardados vão de {stored['open_time'].min():%Y-%m-%d}"
                    f" a {stored['open_time'].max():%Y-%m-%d}"
                    if stored.height
                    else "nenhum dado guardado"
                )
                raise MissingDataError(
                    f"sem candles de {self.interval.value} de {inst} entre "
                    f"{self.start:%Y-%m-%d} e {self.end:%Y-%m-%d} ({have})"
                )
            parts.append(bars)
        return pl.concat(parts).sort("available_time", "instrument_id", "open_time")

    def events(self) -> Iterator[Bar]:
        for row in self.frame().iter_rows(named=True):
            inst = str(row["instrument_id"])
            open_time: datetime = row["open_time"]
            yield Bar(
                event_id=f"bar:{inst}:{self.interval.value}:{open_time:%Y%m%dT%H%M}",
                event_time=row["event_time"],
                available_time=row["available_time"],
                instrument=inst,
                interval=self.interval,
                open_time=open_time,
                open=_dec(row["open"]),
                high=_dec(row["high"]),
                low=_dec(row["low"]),
                close=_dec(row["close"]),
                volume=_dec(row["volume"]),
                quote_volume=_dec(row["quote_volume"]),
                trades=int(row["trades"]),
                taker_buy_volume=(
                    None
                    if row.get("taker_buy_base_volume") is None
                    else _dec(row["taker_buy_base_volume"])
                ),
            )
