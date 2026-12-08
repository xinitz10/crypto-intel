"""Build the point-in-time universe from data.binance.vision (SPEC §6.2).

Steps: list every spot symbol that ever had archives (delisted ones included), classify
candidates, download their daily (1d) klines, then select the universe at each monthly
rebalance using only data available at that moment.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.core.market import BarInterval, instrument_id
from crypto_intel.data.connectors.binance_vision import BinanceVisionClient, months_between
from crypto_intel.data.connectors.binance_vision_listing import BinanceVisionLister
from crypto_intel.data.ingest.binance_vision import (
    DOWNLOAD_WORKERS,
    EXCHANGE,
    IngestReport,
    ingest_klines,
    load_bars,
)
from crypto_intel.data.storage import atomic_write, data_dir
from crypto_intel.data.universe import (
    UNIVERSE_SCHEMA,
    Exclusion,
    RenameCheck,
    UniverseConfig,
    build_universe_history,
    check_renames,
    classify_candidates,
)

SYMBOL_WORKERS = 4
EXCLUSIONS_SCHEMA: dict[str, pl.DataType] = {
    "symbol": pl.String(),
    "base": pl.String(),
    "reason": pl.String(),
}


class UniverseBuildError(RuntimeError):
    """Some candidates could not be ingested; the universe is not saved (fail closed)."""

    def __init__(self, failures: dict[str, str]) -> None:
        self.failures = failures
        listed = "; ".join(f"{s}: {e}" for s, e in sorted(failures.items()))
        super().__init__(f"{len(failures)} symbol(s) failed: {listed}")


@dataclass(frozen=True)
class SymbolPlan:
    symbol: str
    first_month: date
    last_month: date
    active: bool  # has the most recent published monthly archive


@dataclass
class UniverseBuildReport:
    symbols_listed: int = 0
    candidates: int = 0
    exclusions: list[Exclusion] = field(default_factory=list[Exclusion])
    symbols_with_data: int = 0
    active_symbols: int = 0
    files_downloaded: int = 0
    files_already_present: int = 0
    rebalances: int = 0
    rename_checks: list[RenameCheck] = field(default_factory=list[RenameCheck])
    history: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=UNIVERSE_SCHEMA))


def universe_dir(root: Path) -> Path:
    return root / "normalized" / "universe"


def _month(value: str) -> date:
    year, month = value.split("-")
    return date(int(year), int(month), 1)


def rebalance_times(start: date, end: date, clock: Clock) -> list[datetime]:
    """1st of each month, 00:00 UTC, from ``start`` to ``end`` and never in the future."""
    now = clock.now()
    times = [datetime(m.year, m.month, 1, tzinfo=UTC) for m in months_between(start, end)]
    return [t for t in times if t <= now]


def plan_downloads(
    lister: BinanceVisionLister,
    candidates: list[str],
    cfg: UniverseConfig,
    interval: BarInterval = BarInterval.D1,
) -> list[SymbolPlan]:
    """Which months of klines exist for each candidate since ``history_start``."""

    def months_of(symbol: str) -> tuple[str, list[str]]:
        return symbol, lister.kline_months(symbol, interval.value)

    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        listed = list(pool.map(months_of, candidates))
    in_range = {symbol: [m for m in months if m >= cfg.history_start] for symbol, months in listed}
    latest = max((m[-1] for m in in_range.values() if m), default=None)
    return [
        SymbolPlan(symbol, _month(months[0]), _month(months[-1]), active=months[-1] == latest)
        for symbol, months in in_range.items()
        if months
    ]


def _download(
    client: BinanceVisionClient,
    clock: Clock,
    plans: list[SymbolPlan],
    *,
    data_until: date,
    root: Path,
    interval: BarInterval = BarInterval.D1,
) -> list[IngestReport]:
    def one(plan: SymbolPlan) -> IngestReport | str:
        # Active symbols: monthly archives up to ``data_until``, with the daily fallback for
        # months not yet published. Delisted symbols: only the months that exist.
        end = max(plan.last_month, data_until) if plan.active else plan.last_month
        try:
            return ingest_klines(
                client,
                clock,
                symbol=plan.symbol,
                interval=interval,
                start=plan.first_month,
                end=end,
                root=root,
                daily_fallback=plan.active,
            )
        except Exception as exc:
            return f"{type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=SYMBOL_WORKERS) as pool:
        results = list(pool.map(one, plans))
    failures = {
        plan.symbol: result
        for plan, result in zip(plans, results, strict=True)
        if isinstance(result, str)
    }
    if failures:
        raise UniverseBuildError(failures)
    return [r for r in results if not isinstance(r, str)]


def load_daily_bars(symbols: list[str], root: Path) -> pl.DataFrame:
    frames: list[pl.DataFrame] = []
    for symbol in symbols:
        bars = load_bars(instrument_id(EXCHANGE, symbol), BarInterval.D1, root)
        if not bars.is_empty():
            frames.append(
                bars.select(
                    "instrument_id", "open_time", "available_time", "open", "close", "quote_volume"
                )
            )
    return pl.concat(frames) if frames else pl.DataFrame()


def build_universe(
    lister: BinanceVisionLister,
    client: BinanceVisionClient,
    clock: Clock,
    cfg: UniverseConfig,
    *,
    start: date,
    end: date,
    root: Path | None = None,
) -> UniverseBuildReport:
    """Download what is needed and compute the universe for every month in [start, end]."""
    root = root or data_dir()
    report = UniverseBuildReport()
    symbols = [s for s in lister.spot_kline_symbols() if s.endswith(cfg.quote_asset)]
    report.symbols_listed = len(symbols)
    candidates, report.exclusions = classify_candidates(symbols, cfg)
    report.candidates = len(candidates)

    times = rebalance_times(start, end, clock)
    report.rebalances = len(times)
    plans = plan_downloads(lister, candidates, cfg)
    report.symbols_with_data = len(plans)
    report.active_symbols = sum(p.active for p in plans)
    if times:
        last = times[-1].date()
        data_until = date(last.year - (last.month == 1), (last.month - 2) % 12 + 1, 1)
        for ingest in _download(client, clock, plans, data_until=data_until, root=root):
            report.files_downloaded += ingest.files_downloaded
            report.files_already_present += ingest.files_already_present

    bars = load_daily_bars([p.symbol for p in plans], root)
    if not bars.is_empty():
        report.rename_checks = check_renames(bars, cfg)
        report.history = build_universe_history(bars, times, cfg)
    save_universe(report.history, report.exclusions, root)
    return report


def save_universe(history: pl.DataFrame, exclusions: list[Exclusion], root: Path) -> None:
    folder = universe_dir(root)
    atomic_write(folder / "history.parquet", history.write_parquet)
    excluded = pl.DataFrame(
        [(e.symbol, e.base, e.reason) for e in exclusions],
        schema=EXCLUSIONS_SCHEMA,
        orient="row",
    )
    atomic_write(folder / "exclusions.parquet", excluded.write_parquet)


def load_universe_history(root: Path | None = None) -> pl.DataFrame:
    path = universe_dir(root or data_dir()) / "history.parquet"
    return pl.read_parquet(path) if path.exists() else pl.DataFrame(schema=UNIVERSE_SCHEMA)


def load_exclusions(root: Path | None = None) -> pl.DataFrame:
    path = universe_dir(root or data_dir()) / "exclusions.parquet"
    return pl.read_parquet(path) if path.exists() else pl.DataFrame(schema=EXCLUSIONS_SCHEMA)


def universe_symbols(history: pl.DataFrame, cfg: UniverseConfig) -> list[str]:
    """Every symbol that was ever in the universe, plus the older names of renamed tokens
    (MATIC for POL), so their whole history can be downloaded."""
    symbols = {str(i).split(":", 1)[1] for i in history["instrument_id"].unique()}
    quote = cfg.quote_asset
    changed = True
    while changed:
        changed = False
        for r in cfg.renames:
            if f"{r.new}{quote}" in symbols and f"{r.old}{quote}" not in symbols:
                symbols.add(f"{r.old}{quote}")
                changed = True
    return sorted(symbols)


@dataclass
class BarsReport:
    symbols: list[str] = field(default_factory=list[str])
    files_downloaded: int = 0
    files_already_present: int = 0
    rows_written: int = 0
    months_from_daily: int = 0


def ingest_universe_bars(
    lister: BinanceVisionLister,
    client: BinanceVisionClient,
    clock: Clock,
    cfg: UniverseConfig,
    *,
    interval: BarInterval,
    root: Path | None = None,
) -> BarsReport:
    """Download ``interval`` klines (e.g. 1h) for every symbol that was ever in the universe,
    from ``history_start`` until yesterday (daily archives for the months not yet published)."""
    root = root or data_dir()
    history = load_universe_history(root)
    report = BarsReport(symbols=universe_symbols(history, cfg) if history.height else [])
    if not report.symbols:
        return report
    plans = plan_downloads(lister, report.symbols, cfg, interval)
    today = clock.now().date()
    for ingest in _download(
        client, clock, plans, data_until=today.replace(day=1), root=root, interval=interval
    ):
        report.files_downloaded += ingest.files_downloaded
        report.files_already_present += ingest.files_already_present
        report.rows_written += ingest.rows_written
        report.months_from_daily += len(ingest.months_from_daily)
    return report
