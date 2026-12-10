"""Continuous recording of data the exchange keeps only for a short time (F1.12, ADR-0005).

Every minute (aligned to the clock):
- spot order book, top 20 levels per side, for each symbol (``depth``, weight 5 each);
- futures mark price, index price and funding of every contract in one call (``mark``).
Every 5 minutes:
- futures open interest (``oi``), taker buy/sell volume (``taker``) and the long/short
  account ratio (``ls``) for each symbol that has a USDT perpetual.
Once a day: the spot ``exchangeInfo`` (symbol rules, point-in-time universe).

Each answer is stored raw (one immutable JSONL file per dataset per cycle) and as rows
with ``available_time`` = when we received it. Rows are buffered and written as Parquet
every ``flush_every``; a crash loses at most that much normalized data, never the raw.
A failed request is counted and skipped; HTTP 418 (IP banned) stops everything.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.core.logging import get_logger
from crypto_intel.data.connectors.binance_futures import BinanceFuturesClient
from crypto_intel.data.connectors.binance_market import BinanceBannedError, BinanceMarketClient
from crypto_intel.data.ingest.binance_market import snapshot_symbol_rules
from crypto_intel.data.storage import atomic_write, data_dir, write_raw_once

SOURCE = "binance_api"
DEPTH_LEVELS = 20
MINUTE = timedelta(minutes=1)
FUTURES_EVERY_MINUTES = 5
DATASETS = ("depth", "mark", "oi", "taker", "ls")

log = get_logger("short_history")


def _ms(value: Any) -> datetime:
    return datetime.fromtimestamp(int(value) / 1000, tz=UTC)


def _stamp(t: datetime) -> str:
    return t.strftime("%Y%m%dT%H%M%SZ")


def live_dir(root: Path, dataset: str) -> Path:
    return root / "normalized" / "live" / dataset


@dataclass
class RecorderStats:
    cycles: int = 0
    ok: dict[str, int] = field(default_factory=lambda: dict.fromkeys(DATASETS, 0))
    failed: dict[str, int] = field(default_factory=lambda: dict.fromkeys(DATASETS, 0))
    errors: list[str] = field(default_factory=list[str])
    rules_snapshots: int = 0


class ShortHistoryRecorder:
    def __init__(
        self,
        spot: BinanceMarketClient,
        futures: BinanceFuturesClient,
        clock: Clock,
        symbols: list[str],
        root: Path | None = None,
        flush_every: timedelta = timedelta(minutes=15),
    ) -> None:
        self.spot, self.futures, self.clock = spot, futures, clock
        self.symbols = symbols
        self.root = root or data_dir()
        self.flush_every = flush_every
        self.perpetuals: list[str] = []
        self.stats = RecorderStats()
        self._rows: dict[str, list[dict[str, Any]]] = {d: [] for d in DATASETS}
        self._raw: dict[str, list[str]] = {d: [] for d in DATASETS}
        self._last_flush: datetime | None = None
        self._rules_day: date | None = None

    # -- setup -------------------------------------------------------------------------

    def setup(self) -> None:
        available = self.futures.perpetual_symbols()
        self.perpetuals = [s for s in self.symbols if s in available]

    # -- one request -------------------------------------------------------------------

    def _fetch(self, dataset: str, symbol: str, call: Callable[[], bytes]) -> Any | None:
        try:
            payload = call()
        except BinanceBannedError:
            raise
        except httpx.HTTPStatusError as exc:
            self._fail(dataset, f"{dataset} {symbol}: HTTP {exc.response.status_code}")
            return None
        except (httpx.HTTPError, ValueError) as exc:
            self._fail(dataset, f"{dataset} {symbol}: {type(exc).__name__}: {exc}")
            return None
        received = self.clock.now()
        try:
            body = json.loads(payload)
        except ValueError as exc:
            self._fail(dataset, f"{dataset} {symbol}: resposta não é JSON ({exc})")
            return None
        self._raw[dataset].append(
            json.dumps(
                {"symbol": symbol, "received": received.isoformat(), "body": body},
                separators=(",", ":"),
            )
        )
        return body, received

    def _fail(self, dataset: str, message: str) -> None:
        self.stats.failed[dataset] += 1
        if len(self.stats.errors) < 50:
            self.stats.errors.append(message)
        log.warning("short_history_request_failed", error=message)

    # -- datasets ----------------------------------------------------------------------

    def _depth(self, symbol: str) -> None:
        got = self._fetch("depth", symbol, lambda: self.spot.depth_raw(symbol, DEPTH_LEVELS))
        if got is None:
            return
        body, received = got
        for side in ("bids", "asks"):
            for level, (price, qty) in enumerate(body.get(side, [])[:DEPTH_LEVELS]):
                self._rows["depth"].append(
                    {
                        "symbol": symbol,
                        "last_update_id": int(body.get("lastUpdateId", 0)),
                        "side": side[:-1],
                        "level": level,
                        "price": str(price),
                        "qty": str(qty),
                        "available_time": received,
                    }
                )
        self.stats.ok["depth"] += 1

    def _mark(self) -> None:
        got = self._fetch("mark", "ALL", self.futures.premium_index_raw)
        if got is None:
            return
        body, received = got
        wanted = set(self.perpetuals)
        for item in body:
            if item.get("symbol") not in wanted:
                continue
            mark, index = float(item["markPrice"]), float(item["indexPrice"])
            self._rows["mark"].append(
                {
                    "symbol": item["symbol"],
                    "mark_price": str(item["markPrice"]),
                    "index_price": str(item["indexPrice"]),
                    "basis_bps": (mark / index - 1) * 1e4 if index else None,
                    "last_funding_rate": str(item["lastFundingRate"]),
                    "next_funding_time": _ms(item["nextFundingTime"]),
                    "exchange_time": _ms(item["time"]),
                    "available_time": received,
                }
            )
            self.stats.ok["mark"] += 1

    def _open_interest(self, symbol: str) -> None:
        got = self._fetch("oi", symbol, lambda: self.futures.open_interest_raw(symbol))
        if got is None:
            return
        body, received = got
        self._rows["oi"].append(
            {
                "symbol": symbol,
                "open_interest": str(body["openInterest"]),
                "exchange_time": _ms(body["time"]),
                "available_time": received,
            }
        )
        self.stats.ok["oi"] += 1

    def _period_row(self, dataset: str, symbol: str, call: Callable[[], bytes]) -> None:
        got = self._fetch(dataset, symbol, call)
        if got is None:
            return
        body, received = got
        if not body:
            self._fail(dataset, f"{dataset} {symbol}: resposta vazia")
            return
        item = body[-1]
        row: dict[str, Any] = {
            "symbol": symbol,
            "period_time": _ms(item["timestamp"]),
            "available_time": received,
        }
        keys = (
            ("buySellRatio", "buyVol", "sellVol")
            if dataset == "taker"
            else ("longShortRatio", "longAccount", "shortAccount")
        )
        row.update({k: str(item[k]) for k in keys})
        self._rows[dataset].append(row)
        self.stats.ok[dataset] += 1

    # -- cycle -------------------------------------------------------------------------

    def tick(self, slot: datetime) -> None:
        """One cycle for the minute ``slot`` (the scheduled time, not the arrival time)."""
        self.stats.cycles += 1
        if self._rules_day != slot.date():
            try:
                snapshot_symbol_rules(self.spot, self.clock, self.root)
                self.stats.rules_snapshots += 1
                self._rules_day = slot.date()
            except BinanceBannedError:
                raise
            except (httpx.HTTPError, ValueError) as exc:
                log.warning("short_history_rules_failed", error=str(exc))
        for symbol in self.symbols:
            self._depth(symbol)
        if self.perpetuals:
            self._mark()
        if slot.minute % FUTURES_EVERY_MINUTES == 0:
            for symbol in self.perpetuals:
                self._open_interest(symbol)
                self._period_row("taker", symbol, lambda s=symbol: self.futures.taker_ratio_raw(s))
                self._period_row("ls", symbol, lambda s=symbol: self.futures.long_short_raw(s))
        self._write_raw(slot)
        if self._last_flush is None:
            self._last_flush = slot
        elif slot - self._last_flush >= self.flush_every:
            self.flush()

    def _write_raw(self, slot: datetime) -> None:
        for dataset, lines in self._raw.items():
            if lines:
                path = (
                    self.root
                    / "raw"
                    / SOURCE
                    / "live"
                    / dataset
                    / f"{slot:%Y/%m/%d}"
                    / f"{_stamp(slot)}.jsonl"
                )
                write_raw_once(path, ("\n".join(lines) + "\n").encode())
                lines.clear()

    def flush(self) -> None:
        now = self.clock.now()
        for dataset, rows in self._rows.items():
            if not rows:
                continue
            frame = pl.DataFrame(rows).with_columns(
                pl.col(pl.Datetime).dt.cast_time_unit("us").dt.replace_time_zone("UTC")
            )
            target = live_dir(self.root, dataset) / f"{now:%Y-%m-%d}" / f"{_stamp(now)}.parquet"
            atomic_write(target, frame.write_parquet)
            rows.clear()
        self._last_flush = now


def next_slot(now: datetime) -> datetime:
    return now.replace(second=0, microsecond=0) + MINUTE


def run_recorder(
    recorder: ShortHistoryRecorder,
    duration: timedelta | None,
    sleep: Callable[[float], None] = time.sleep,
) -> RecorderStats:
    """Tick at the start of every minute until ``duration`` has passed (None = forever)."""
    recorder.setup()
    end = None if duration is None else recorder.clock.now() + duration
    try:
        while True:
            slot = next_slot(recorder.clock.now())
            if end is not None and slot > end:
                break
            wait = (slot - recorder.clock.now()).total_seconds()
            if wait > 0:
                sleep(wait)
            recorder.tick(slot)
    finally:
        recorder.flush()
    return recorder.stats


@dataclass(frozen=True)
class Coverage:
    dataset: str
    expected: int
    found: int

    @property
    def ratio(self) -> float:
        return self.found / self.expected if self.expected else 0.0


def _found(root: Path, dataset: str, start: datetime, end: datetime) -> pl.DataFrame:
    files = sorted(live_dir(root, dataset).rglob("*.parquet"))
    if not files:
        return pl.DataFrame()
    frame = pl.concat([pl.read_parquet(f) for f in files], how="diagonal_relaxed")
    return frame.filter(pl.col("available_time").is_between(start, end, closed="left"))


def coverage(
    root: Path, start: datetime, end: datetime, symbols: int, perpetuals: int
) -> list[Coverage]:
    """Rows found vs. expected in [start, end): one per symbol and minute (depth, mark) or
    per symbol and 5-minute period (oi, taker, ls). Repeated periods count once."""
    minutes = int((end - start) / MINUTE)
    periods = minutes // FUTURES_EVERY_MINUTES
    out: list[Coverage] = []
    for dataset in DATASETS:
        frame = _found(root, dataset, start, end)
        if frame.is_empty():
            count = 0
        elif dataset == "depth":
            count = frame.select("symbol", "available_time").unique().height
        elif dataset in ("taker", "ls"):
            count = frame.select("symbol", "period_time").unique().height
        else:
            count = frame.height
        expected = {
            "depth": minutes * symbols,
            "mark": minutes * perpetuals,
        }.get(dataset, periods * perpetuals)
        out.append(Coverage(dataset, expected, count))
    return out
