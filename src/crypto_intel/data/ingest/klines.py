"""Kline ingestion: data.binance.vision archive -> raw (immutable) -> normalized Parquet."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.core.market import BarInterval, MarketType, instrument_id
from crypto_intel.data.connectors.binance_vision import (
    SOURCE,
    ArchiveNotFoundError,
    BinanceVisionClient,
    KlineArchive,
    months_between,
)
from crypto_intel.data.normalize.klines import find_gaps, normalize_klines, read_kline_zip
from crypto_intel.data.storage import atomic_write, data_dir

EXCHANGE = "BINANCE"


def normalized_bars_dir(root: Path, instrument: str, interval: BarInterval) -> Path:
    safe = instrument.replace(":", "_")
    return root / "normalized" / "bars" / safe / interval.value


@dataclass
class IngestReport:
    instrument: str
    interval: BarInterval
    months_requested: int = 0
    months_downloaded: int = 0
    months_already_present: int = 0
    months_missing: list[str] = field(default_factory=list[str])
    bars_written: int = 0


def ingest_monthly_klines(
    client: BinanceVisionClient,
    clock: Clock,
    *,
    symbol: str,
    interval: BarInterval,
    start: date,
    end: date,
    market: MarketType = MarketType.SPOT,
    root: Path | None = None,
) -> IngestReport:
    """Download, verify, store and normalize monthly kline archives (idempotent)."""
    root = root or data_dir()
    inst = instrument_id(EXCHANGE, symbol)
    report = IngestReport(instrument=inst, interval=interval)
    out_dir = normalized_bars_dir(root, inst, interval)
    for month in months_between(start, end):
        report.months_requested += 1
        archive = KlineArchive(market=market, symbol=symbol.upper(), interval=interval, month=month)
        try:
            result = client.download(archive, root)
        except ArchiveNotFoundError:
            report.months_missing.append(f"{month:%Y-%m}")
            continue
        if result.downloaded:
            report.months_downloaded += 1
        else:
            report.months_already_present += 1
        bars = normalize_klines(
            read_kline_zip(result.path),
            source=SOURCE,
            instrument_id=inst,
            interval=interval,
            ingest_time=clock.now(),
        )
        target = out_dir / f"{month:%Y-%m}.parquet"
        atomic_write(target, lambda tmp, df=bars: df.write_parquet(tmp))
        report.bars_written += bars.height
    return report


def load_bars(instrument: str, interval: BarInterval, root: Path | None = None) -> pl.DataFrame:
    """Load all normalized bars for one instrument/interval, sorted by open_time."""
    folder = normalized_bars_dir(root or data_dir(), instrument, interval)
    files = sorted(folder.glob("*.parquet"))
    if not files:
        return pl.DataFrame()
    return pl.concat([pl.read_parquet(f) for f in files]).sort("open_time")


@dataclass(frozen=True)
class BarsSummary:
    rows: int
    first_open_time: str | None
    last_open_time: str | None
    gaps: int
    missing_bars: int


def summarize_bars(bars: pl.DataFrame, interval: BarInterval) -> BarsSummary:
    if bars.is_empty():
        return BarsSummary(0, None, None, 0, 0)
    gaps = find_gaps(bars, interval)
    missing = int(gaps["missing_bars"].sum()) if gaps.height else 0
    return BarsSummary(
        rows=bars.height,
        first_open_time=str(bars.item(0, "open_time")),
        last_open_time=str(bars.item(-1, "open_time")),
        gaps=gaps.height,
        missing_bars=missing,
    )
