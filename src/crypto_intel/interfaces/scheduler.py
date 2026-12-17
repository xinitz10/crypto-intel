# APScheduler 3.x ships no type stubs; its calls are wrapped below with explicit types.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
"""Scheduled jobs (F3.07, ADR-0004): APScheduler in a long-running process.

At 08:00 America/Sao_Paulo, fetch the new daily candles and the data from outside the price
(Fear & Greed, stablecoins, Coin Metrics; F5.02), then write the daily report and save the
day's snapshot. On Mondays at 08:15, write the weekly report (F5.06) from the
stored files. A failed download never stops the
report: the report's data-health section says the data is late. Every run is written
to ``job_runs`` in Postgres when a store is given (F1.13).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from crypto_intel.core.clock import Clock
from crypto_intel.core.events import BarInterval
from crypto_intel.core.logging import get_logger
from crypto_intel.data.connectors.binance_vision import BinanceVisionClient
from crypto_intel.data.ingest.binance_vision import ingest_klines
from crypto_intel.data.job_runs import JobRunStore, run_recorded
from crypto_intel.data.storage import data_dir
from crypto_intel.intelligence.snapshot import SnapshotMismatchError, save_snapshot
from crypto_intel.reporting.daily import (
    DISPLAY_TZ,
    build_daily_report,
    report_path,
    save_daily_report,
)
from crypto_intel.reporting.market_state import load_market

EXCHANGE = "BINANCE"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
REPORT_HOUR = 8
STATUS_JSON = Path("docs/STATUS.json")

log = get_logger("scheduler")


def _months_to_fetch(today: date) -> tuple[date, date]:
    """Previous month to current month: covers the month boundary and late files."""
    first = today.replace(day=1)
    prev = date(first.year - 1, 12, 1) if first.month == 1 else first.replace(month=first.month - 1)
    return prev, first


def refresh_external(clock: Clock, root: Path) -> list[str]:
    """Download the data from outside the price; returns the sources that failed (a failure
    keeps the stored data as it was, and the report then shows older values or n/d)."""
    from crypto_intel.data.connectors.alternative_me import AlternativeMeClient  # noqa: PLC0415
    from crypto_intel.data.connectors.coinmetrics import CoinMetricsClient  # noqa: PLC0415
    from crypto_intel.data.connectors.defillama import DefiLlamaClient  # noqa: PLC0415
    from crypto_intel.data.ingest.liquidity import ingest_stablecoin_supply  # noqa: PLC0415
    from crypto_intel.data.ingest.onchain import ingest_onchain  # noqa: PLC0415
    from crypto_intel.data.ingest.sentiment import ingest_fear_greed  # noqa: PLC0415

    steps: tuple[tuple[str, Callable[[], object]], ...] = (
        ("medo-ganancia", lambda: ingest_fear_greed(AlternativeMeClient(), clock, root)),
        ("stablecoins", lambda: ingest_stablecoin_supply(DefiLlamaClient(), clock, root)),
        ("blockchain", lambda: ingest_onchain(CoinMetricsClient(), clock, root)),
    )
    return run_steps(steps)


def run_steps(steps: tuple[tuple[str, Callable[[], object]], ...]) -> list[str]:
    failed: list[str] = []
    for name, step in steps:
        try:
            step()
        except Exception as exc:
            log.error("external_download_failed", source=name, error=str(exc))
            failed.append(name)
    return failed


def daily_job(
    clock: Clock,
    client: Any,
    root: Path | None = None,
    symbols: tuple[str, ...] = SYMBOLS,
    download: bool = True,
    refresh: Callable[[Clock, Path], list[str]] | None = None,
) -> Path:
    root = root or data_dir()
    now = clock.now()
    if download and refresh is not None:
        refresh(clock, root)
    if download:
        start, end = _months_to_fetch(now.date())
        for sym in symbols:
            try:
                ingest_klines(
                    client,
                    clock,
                    symbol=sym,
                    interval=BarInterval.D1,
                    start=start,
                    end=end,
                    root=root,
                )
            except Exception as exc:
                log.error("daily_download_failed", symbol=sym, error=str(exc))
    insts = [f"{EXCHANGE}:{s}" for s in symbols]
    data = load_market(insts, root=root)
    report = build_daily_report(data, insts, now, root)
    try:
        save_snapshot(report.snapshot, root)
    except SnapshotMismatchError as exc:
        log.warning("snapshot_differs_from_saved", path=str(exc))
    path = save_daily_report(report, root, now)
    log.info("daily_report_written", path=str(path), day=report.day)
    return path


def recorded_daily_job(
    store: JobRunStore | None,
    clock: Clock,
    client: Any,
    root: Path | None = None,
    refresh: Callable[[Clock, Path], list[str]] | None = None,
) -> Path:
    """The daily job with its run written to ``job_runs`` (F1.13)."""
    return run_recorded(
        store, clock, "daily_report", lambda: daily_job(clock, client, root, refresh=refresh)
    )


def weekly_job(clock: Clock, root: Path | None = None) -> Path:
    from crypto_intel.interfaces.weekly_report import (  # noqa: PLC0415
        build_weekly_report,
        save_weekly_report,
    )

    root = root or data_dir()
    report = build_weekly_report(root, clock.now(), STATUS_JSON)
    path = save_weekly_report(report, root)
    log.info("weekly_report_written", path=str(path), week=report.week)
    return path


def recorded_weekly_job(store: JobRunStore | None, clock: Clock, root: Path | None = None) -> Path:
    return run_recorded(store, clock, "weekly_report", lambda: weekly_job(clock, root))


def weekly_trigger() -> CronTrigger:
    return CronTrigger(day_of_week="mon", hour=REPORT_HOUR, minute=15, timezone=DISPLAY_TZ)


def report_trigger() -> CronTrigger:
    return CronTrigger(hour=REPORT_HOUR, minute=0, timezone=DISPLAY_TZ)


def next_report_time(now: datetime) -> datetime:
    nxt = cast("datetime | None", report_trigger().get_next_fire_time(None, now))
    if nxt is None:  # pragma: no cover - a daily cron always has a next time
        raise RuntimeError("no next run time")
    return nxt


def missed_today(now: datetime, root: Path | None = None) -> bool:
    """Past 08:00 in São Paulo and today's report not written yet (PC was off or asleep)."""
    local = now.astimezone(DISPLAY_TZ)
    return local.hour >= REPORT_HOUR and not report_path(root or data_dir(), now).exists()


def build_scheduler(
    clock: Clock, root: Path | None = None, store: JobRunStore | None = None
) -> BlockingScheduler:
    logging.getLogger("apscheduler").setLevel(logging.WARNING)  # its INFO lines are noise
    scheduler = BlockingScheduler(timezone=DISPLAY_TZ)
    scheduler.add_job(
        recorded_daily_job,
        report_trigger(),
        kwargs={
            "store": store,
            "clock": clock,
            "client": BinanceVisionClient(),
            "root": root,
            "refresh": refresh_external,
        },
        id="daily_report",
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,  # PC asleep at 08:00: still run if it wakes within 1 h
    )
    scheduler.add_job(
        recorded_weekly_job,
        weekly_trigger(),
        kwargs={"store": store, "clock": clock, "root": root},
        id="weekly_report",
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    if missed_today(clock.now(), root):  # started after 08:00 without today's report
        scheduler.add_job(
            recorded_daily_job,
            kwargs={
                "store": store,
                "clock": clock,
                "client": BinanceVisionClient(),
                "root": root,
                "refresh": refresh_external,
            },
            id="daily_report_catch_up",
        )
    return scheduler
