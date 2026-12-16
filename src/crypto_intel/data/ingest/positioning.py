"""Download the futures positioning (funding, open interest) that strategy C2 reads.

Only for the coins of the point-in-time universe that have a USD-M perpetual, and only for
the months each coin was in the universe plus the month before (the 24-hour open interest
change at the start of a month needs the end of the previous one). Public archives of
data.binance.vision; nothing here trades futures.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.data.connectors.binance_futures import match_perpetuals
from crypto_intel.data.connectors.binance_vision import BinanceVisionClient
from crypto_intel.data.connectors.binance_vision_listing import BinanceVisionLister
from crypto_intel.data.ingest.binance_vision import (
    IngestReport,
    ingest_funding,
    ingest_metrics,
)
from crypto_intel.data.ingest.universe import load_universe_history
from crypto_intel.data.storage import data_dir

FUNDING_LISTING = "data/futures/um/monthly/fundingRate/"
METRICS_LISTING = "data/futures/um/daily/metrics/"
SYMBOL_WORKERS = 4


def _previous(month: date) -> date:
    return date(month.year - 1, 12, 1) if month.month == 1 else date(month.year, month.month - 1, 1)


def positioning_plan(
    history: pl.DataFrame, available: set[str], start: date, end: date
) -> dict[str, list[date]]:
    """Perpetual symbol -> months to download (universe months in ``[start, end]`` + the one
    before each). Coins without a perpetual are left out."""
    months: dict[str, set[date]] = {}
    for row in history.select("rebalance_time", "instrument_id").iter_rows():
        month = date(row[0].year, row[0].month, 1)
        if start <= month <= end:
            months.setdefault(str(row[1]).split(":", 1)[-1], set()).add(month)
    perps = match_perpetuals(sorted(months), available)
    plan: dict[str, list[date]] = {}
    for spot, contract in perps.items():
        wanted = months[spot] | {_previous(m) for m in months[spot]}
        plan[contract.symbol] = sorted(wanted)
    return plan


def listed_perpetuals(lister: BinanceVisionLister) -> set[str]:
    """Perpetuals that have both funding and open-interest archives."""

    def names(prefix: str) -> set[str]:
        return {p[len(prefix) :].strip("/") for p in lister.list(prefix).prefixes}

    return names(FUNDING_LISTING) & names(METRICS_LISTING)


@dataclass
class PositioningReport:
    coins_in_universe: int = 0
    perpetuals: list[str] = field(default_factory=list[str])
    files_downloaded: int = 0
    files_already_present: int = 0
    files_missing: int = 0
    rows_written: int = 0
    failures: dict[str, str] = field(default_factory=dict[str, str])


def ingest_positioning(
    lister: BinanceVisionLister,
    client: BinanceVisionClient,
    clock: Clock,
    *,
    start: date,
    end: date,
    root: Path | None = None,
) -> PositioningReport:
    root = root or data_dir()
    history = load_universe_history(root)
    report = PositioningReport(coins_in_universe=history["instrument_id"].n_unique())
    if history.is_empty():
        return report
    plan = positioning_plan(history, listed_perpetuals(lister), start, end)
    report.perpetuals = sorted(plan)

    def one(symbol: str) -> list[IngestReport] | str:
        try:
            return [
                ingest(client, clock, symbol=symbol, start=month, end=month, root=root)
                for month in plan[symbol]
                for ingest in (ingest_funding, ingest_metrics)
            ]
        except Exception as exc:  # one coin failing must not hide the others
            return f"{type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=SYMBOL_WORKERS) as pool:
        results = list(pool.map(one, report.perpetuals))
    for symbol, result in zip(report.perpetuals, results, strict=True):
        if isinstance(result, str):
            report.failures[symbol] = result
            continue
        for r in result:
            report.files_downloaded += r.files_downloaded
            report.files_already_present += r.files_already_present
            report.files_missing += len(r.missing)
            report.rows_written += r.rows_written
    return report
