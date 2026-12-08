"""Ingestion from data.binance.vision -> raw (immutable) -> normalized Parquet.

Datasets:
- spot klines: monthly archives, falling back to daily archives for months not yet
  published (the current month and, for a few days, the previous one);
- USD-M funding rates: monthly archives (analysis only);
- USD-M metrics (open interest, long/short ratios, 5 min): daily archives (analysis only).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.core.market import BarInterval, MarketType, instrument_id
from crypto_intel.data.connectors.binance_vision import (
    SOURCE,
    ArchiveNotFoundError,
    BinanceVisionClient,
    Dataset,
    DownloadResult,
    Period,
    VisionArchive,
    days_in_month,
    kline_archive,
    months_between,
)
from crypto_intel.data.normalize.derivatives import (
    METRICS_WINDOW,
    find_time_gaps,
    normalize_funding,
    normalize_metrics,
)
from crypto_intel.data.normalize.klines import find_gaps, normalize_klines, read_kline_zip
from crypto_intel.data.storage import atomic_write, data_dir

EXCHANGE = "BINANCE"
USDM_EXCHANGE = "BINANCE-USDM"
DOWNLOAD_WORKERS = 16


def _safe(instrument: str) -> str:
    return instrument.replace(":", "_")


def normalized_bars_dir(root: Path, instrument: str, interval: BarInterval) -> Path:
    return root / "normalized" / "bars" / _safe(instrument) / interval.value


def normalized_dataset_dir(root: Path, dataset: str, instrument: str) -> Path:
    return root / "normalized" / dataset / _safe(instrument)


@dataclass
class IngestReport:
    instrument: str
    dataset: str
    files_requested: int = 0
    files_downloaded: int = 0
    files_already_present: int = 0
    missing: list[str] = field(default_factory=list[str])
    months_from_daily: list[str] = field(default_factory=list[str])
    rows_written: int = 0

    def record(self, result: DownloadResult | None, label: str) -> None:
        self.files_requested += 1
        if result is None:
            self.missing.append(label)
        elif result.downloaded:
            self.files_downloaded += 1
        else:
            self.files_already_present += 1


def _fetch(
    client: BinanceVisionClient, archives: Iterable[VisionArchive], root: Path
) -> list[tuple[VisionArchive, DownloadResult | None]]:
    """Download archives in parallel; a missing archive yields ``None``."""

    def one(archive: VisionArchive) -> tuple[VisionArchive, DownloadResult | None]:
        try:
            return archive, client.download(archive, root)
        except ArchiveNotFoundError:
            return archive, None

    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        return list(pool.map(one, archives))


def _yesterday(clock: Clock) -> date:
    return clock.now().date() - timedelta(days=1)


def _write_month(target: Path, frames: list[pl.DataFrame]) -> int:
    if not frames:
        return 0
    df = pl.concat(frames).sort("event_time")
    atomic_write(target, df.write_parquet)
    return df.height


def ingest_klines(
    client: BinanceVisionClient,
    clock: Clock,
    *,
    symbol: str,
    interval: BarInterval,
    start: date,
    end: date,
    root: Path | None = None,
    daily_fallback: bool = True,
) -> IngestReport:
    """Spot klines: monthly archives, falling back to daily archives when not yet published.

    ``daily_fallback=False`` skips the per-day attempts for missing months (useful for
    delisted symbols, where every missing month would otherwise cost ~30 requests).
    """
    root = root or data_dir()
    symbol = symbol.upper()
    inst = instrument_id(EXCHANGE, symbol)
    report = IngestReport(instrument=inst, dataset=f"bars {interval.value}")
    out_dir = normalized_bars_dir(root, inst, interval)
    yesterday = _yesterday(clock)
    months = [m for m in months_between(start, end) if m <= yesterday]
    monthly = _fetch(client, [kline_archive(symbol, interval, m) for m in months], root)

    def normalize(path: Path) -> pl.DataFrame:
        return normalize_klines(
            read_kline_zip(path),
            source=SOURCE,
            instrument_id=inst,
            interval=interval,
            ingest_time=clock.now(),
        )

    for archive, result in monthly:
        label = f"{archive.day:%Y-%m}"
        if result is not None:
            report.record(result, label)
            report.rows_written += _write_month(
                out_dir / f"{label}.parquet", [normalize(result.path)]
            )
            continue
        if not daily_fallback:
            report.record(None, label)
            continue
        days = days_in_month(archive.day, until=yesterday)
        daily = _fetch(
            client, [kline_archive(symbol, interval, d, Period.DAILY) for d in days], root
        )
        for day_archive, day_result in daily:
            report.record(day_result, f"{day_archive.day:%Y-%m-%d}")
        frames = [normalize(r.path) for _, r in daily if r is not None]
        if frames:
            report.months_from_daily.append(label)
        report.rows_written += _write_month(out_dir / f"{label}.parquet", frames)
    return report


def ingest_funding(
    client: BinanceVisionClient,
    clock: Clock,
    *,
    symbol: str,
    start: date,
    end: date,
    root: Path | None = None,
) -> IngestReport:
    """USD-M perpetual funding rates (monthly archives only)."""
    root = root or data_dir()
    symbol = symbol.upper()
    inst = instrument_id(USDM_EXCHANGE, symbol)
    report = IngestReport(instrument=inst, dataset="funding")
    out_dir = normalized_dataset_dir(root, "funding", inst)
    archives = [
        VisionArchive(MarketType.USDM_FUTURES, Dataset.FUNDING_RATE, Period.MONTHLY, symbol, m)
        for m in months_between(start, end)
        if m <= _yesterday(clock)
    ]
    for archive, result in _fetch(client, archives, root):
        label = f"{archive.day:%Y-%m}"
        report.record(result, label)
        if result is not None:
            df = normalize_funding(
                result.path, source=SOURCE, instrument_id=inst, ingest_time=clock.now()
            )
            report.rows_written += _write_month(out_dir / f"{label}.parquet", [df])
    return report


def ingest_metrics(
    client: BinanceVisionClient,
    clock: Clock,
    *,
    symbol: str,
    start: date,
    end: date,
    root: Path | None = None,
) -> IngestReport:
    """USD-M 5-minute metrics: open interest and long/short ratios (daily archives)."""
    root = root or data_dir()
    symbol = symbol.upper()
    inst = instrument_id(USDM_EXCHANGE, symbol)
    report = IngestReport(instrument=inst, dataset="metrics 5m")
    out_dir = normalized_dataset_dir(root, "metrics", inst)
    yesterday = _yesterday(clock)
    for month in months_between(start, end):
        days = days_in_month(month, until=yesterday)
        if not days:
            continue
        archives = [
            VisionArchive(MarketType.USDM_FUTURES, Dataset.METRICS, Period.DAILY, symbol, d)
            for d in days
        ]
        frames: list[pl.DataFrame] = []
        for archive, result in _fetch(client, archives, root):
            report.record(result, f"{archive.day:%Y-%m-%d}")
            if result is not None:
                frames.append(
                    normalize_metrics(
                        result.path, source=SOURCE, instrument_id=inst, ingest_time=clock.now()
                    )
                )
        report.rows_written += _write_month(out_dir / f"{month:%Y-%m}.parquet", frames)
    return report


def _load(folder: Path, sort_by: str) -> pl.DataFrame:
    files = sorted(folder.glob("*.parquet"))
    if not files:
        return pl.DataFrame()
    return pl.concat([pl.read_parquet(f) for f in files]).sort(sort_by)


def load_bars(instrument: str, interval: BarInterval, root: Path | None = None) -> pl.DataFrame:
    """Load all normalized bars for one instrument/interval, sorted by open_time."""
    return _load(normalized_bars_dir(root or data_dir(), instrument, interval), "open_time")


def load_funding(symbol: str, root: Path | None = None) -> pl.DataFrame:
    inst = instrument_id(USDM_EXCHANGE, symbol)
    return _load(normalized_dataset_dir(root or data_dir(), "funding", inst), "event_time")


def load_metrics(symbol: str, root: Path | None = None) -> pl.DataFrame:
    inst = instrument_id(USDM_EXCHANGE, symbol)
    return _load(normalized_dataset_dir(root or data_dir(), "metrics", inst), "event_time")


@dataclass(frozen=True)
class DatasetSummary:
    rows: int
    first: str | None
    last: str | None
    gaps: int
    missing_points: int


def _summary(df: pl.DataFrame, time_col: str, gaps: Callable[[], pl.DataFrame]) -> DatasetSummary:
    if df.is_empty():
        return DatasetSummary(0, None, None, 0, 0)
    g = gaps()
    missing_col = "missing_bars" if "missing_bars" in g.columns else "missing_points"
    return DatasetSummary(
        rows=df.height,
        first=str(df.item(0, time_col)),
        last=str(df.item(-1, time_col)),
        gaps=g.height,
        missing_points=int(g[missing_col].sum()) if g.height else 0,
    )


def summarize_bars(bars: pl.DataFrame, interval: BarInterval) -> DatasetSummary:
    return _summary(bars, "open_time", lambda: find_gaps(bars, interval))


def summarize_funding(df: pl.DataFrame) -> DatasetSummary:
    """Gaps measured against each row's own funding interval (8h for BTC; can change)."""
    if df.is_empty():
        return _summary(df, "event_time", pl.DataFrame)
    hours: int = df.select(pl.col("funding_interval_hours").min()).item() or 8
    return _summary(df, "event_time", lambda: find_time_gaps(df, timedelta(hours=hours)))


def summarize_metrics(df: pl.DataFrame) -> DatasetSummary:
    return _summary(df, "event_time", lambda: find_time_gaps(df, METRICS_WINDOW))
