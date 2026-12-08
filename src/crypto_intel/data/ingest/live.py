"""Live candles from the public Binance WebSocket, with automatic gap repair (F1.08-F1.09).

How it works:

1. before connecting (and after every reconnection) the stored bars of the last
   ``lookback`` are checked; missing closed candles are fetched from the REST API;
2. the combined kline stream delivers updates every ~2 s; only *closed* candles
   (``x = true``) are kept, with ``available_time`` = the moment we actually received them;
3. each batch is stored raw (immutable JSONL) and merged into the monthly Parquet files,
   never replacing a candle that already exists (archives stay authoritative);
4. on any disconnection (Binance closes every connection after 24 h) it waits with
   exponential backoff plus jitter and starts again from step 1.

WebSocket facts verified 2026-12-08 (developers.binance.com, spot web-socket-streams):
market-data-only host ``wss://data-stream.binance.vision``; combined streams at
``/stream?streams=a/b`` wrapped as ``{"stream": ..., "data": ...}``; the server pings every
20 s (the client library answers automatically); at most 1024 streams per connection and
5 incoming messages per second; 300 connection attempts per 5 minutes per IP.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import websockets

from crypto_intel.core.clock import Clock
from crypto_intel.core.logging import get_logger
from crypto_intel.core.market import BarInterval, instrument_id
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.ingest.binance_vision import EXCHANGE, load_bars, normalized_bars_dir
from crypto_intel.data.normalize.klines import (
    normalize_klines,
    raw_klines_frame,
    ws_kline_to_row,
)
from crypto_intel.data.storage import atomic_write, data_dir, sha256_bytes, write_raw_once

DEFAULT_WS_URL = "wss://data-stream.binance.vision"
WS_URL_ENV = "CI_BINANCE_WS_URL"
SOURCE_WS = "binance_ws"
SOURCE_REST = "binance_api"
REST_PAGE = 1000

log = get_logger("live")


def merge_bars(root: Path, inst: str, interval: BarInterval, new: pl.DataFrame) -> int:
    """Merge bars into the monthly files; existing candles win. Returns rows added."""
    if new.is_empty():
        return 0
    folder = normalized_bars_dir(root, inst, interval)
    added = 0
    by_month = new.with_columns(pl.col("open_time").dt.strftime("%Y-%m").alias("_month"))
    for (month,), part in by_month.group_by("_month"):
        target = folder / f"{month}.parquet"
        incoming = part.drop("_month")
        if target.exists():
            existing = pl.read_parquet(target)
            fresh = incoming.join(existing.select("open_time"), on="open_time", how="anti")
            merged = pl.concat([existing, fresh])
        else:
            fresh = incoming
            merged = incoming
        if fresh.height:
            atomic_write(target, merged.sort("open_time").write_parquet)
            added += fresh.height
    return added


def missing_open_times(
    bars: pl.DataFrame, interval: BarInterval, start: datetime, last_closed_open: datetime
) -> list[datetime]:
    """Every candle open time in [start, last_closed_open] that is not stored."""
    step = interval.duration
    have: set[datetime] = set(bars["open_time"].to_list()) if bars.height else set()
    out: list[datetime] = []
    t = start
    while t <= last_closed_open:
        if t not in have:
            out.append(t)
        t += step
    return out


def _floor(t: datetime, interval: BarInterval) -> datetime:
    step = int(interval.duration.total_seconds())
    epoch = int(t.timestamp())
    return datetime.fromtimestamp(epoch - epoch % step, tz=t.tzinfo)


def repair_gaps(
    client: BinanceMarketClient,
    clock: Clock,
    symbol: str,
    *,
    interval: BarInterval,
    lookback: timedelta,
    root: Path | None = None,
) -> int:
    """Fetch every closed candle of the last ``lookback`` that is missing. Returns rows added."""
    root = root or data_dir()
    inst = instrument_id(EXCHANGE, symbol)
    now = clock.now()
    # the candle that opened one interval before the current one is the last closed one
    last_closed_open = _floor(now, interval) - interval.duration
    start = _floor(now - lookback, interval)
    stored = load_bars(inst, interval, root)
    if stored.height:
        stored = stored.filter(pl.col("open_time") >= start)
    missing = missing_open_times(stored, interval, start, last_closed_open)
    if not missing:
        return 0
    rows: list[list[object]] = []
    cursor, last = missing[0], missing[-1]
    while cursor <= last:
        start_ms = int(cursor.timestamp() * 1000)
        end_ms = int((last + interval.duration).timestamp() * 1000) - 1
        payload = client.klines_raw(symbol, interval.value, start_ms, end_ms, REST_PAGE)
        page: list[list[object]] = json.loads(payload)
        if not page:
            break
        _store_raw(root, SOURCE_REST, clock.now(), f"{symbol}_{interval.value}", payload)
        rows += page
        cursor = datetime.fromtimestamp(int(str(page[-1][0])) / 1000, tz=now.tzinfo)
        cursor += interval.duration
    now_ms = int(clock.now().timestamp() * 1000)
    closed = [r for r in rows if int(str(r[6])) < now_ms]  # drop the candle in progress
    if not closed:
        return 0
    bars = normalize_klines(
        raw_klines_frame(closed),
        source=SOURCE_REST,
        instrument_id=inst,
        interval=interval,
        ingest_time=clock.now(),
    )
    return merge_bars(root, inst, interval, bars)


def _store_raw(root: Path, source: str, t: datetime, name: str, payload: bytes) -> None:
    folder = root / "raw" / source / f"{t:%Y/%m/%d}"
    digest = sha256_bytes(payload)[:12]
    write_raw_once(folder / f"{t:%Y%m%dT%H%M%S}Z_{name}_{digest}.json", payload)


@dataclass
class LiveRecorder:
    """Turns WebSocket messages into stored bars. Pure bookkeeping, no network."""

    interval: BarInterval
    clock: Clock
    root: Path
    pending: dict[str, list[tuple[list[object], datetime]]] = field(
        default_factory=dict[str, list[tuple[list[object], datetime]]]
    )
    raw: list[str] = field(default_factory=list[str])
    closed_bars: int = 0

    def handle(self, message: str) -> None:
        received = self.clock.now()
        envelope: dict[str, Any] = json.loads(message)
        data: dict[str, Any] = envelope.get("data", envelope)
        if data.get("e") != "kline":
            return
        k: dict[str, Any] = data["k"]
        if not k.get("x"):
            return  # candle still in progress (not stored: ~1 update every 2 s per symbol)
        self.raw.append(message)
        self.pending.setdefault(str(k["s"]), []).append((ws_kline_to_row(k), received))

    def flush(self) -> int:
        """Store everything received so far. Returns closed candles added."""
        if self.raw:
            payload = ("\n".join(self.raw) + "\n").encode("utf-8")
            _store_raw(self.root, SOURCE_WS, self.clock.now(), self.interval.value, payload)
            self.raw.clear()
        added = 0
        for symbol, items in self.pending.items():
            inst = instrument_id(EXCHANGE, symbol)
            bars = normalize_klines(
                raw_klines_frame([row for row, _ in items]),
                source=SOURCE_WS,
                instrument_id=inst,
                interval=self.interval,
                ingest_time=self.clock.now(),
            )
            # point-in-time: the candle was known when we actually received it
            received = pl.Series("received", [t for _, t in items], pl.Datetime("us", "UTC"))
            bars = bars.with_columns(
                pl.max_horizontal(pl.col("available_time"), received).alias("available_time")
            )
            added += merge_bars(self.root, inst, self.interval, bars)
        self.pending.clear()
        self.closed_bars += added
        return added


def stream_url(symbols: list[str], interval: BarInterval, base: str | None = None) -> str:
    base = (base or os.environ.get(WS_URL_ENV, DEFAULT_WS_URL)).rstrip("/")
    streams = "/".join(f"{s.lower()}@kline_{interval.value}" for s in symbols)
    return f"{base}/stream?streams={streams}"


@dataclass
class LiveStats:
    connections: int = 0
    messages: int = 0
    closed_bars: int = 0
    repaired_bars: int = 0
    errors: list[str] = field(default_factory=list[str])


Connect = Callable[[str], Any]


async def run_live(  # noqa: PLR0913 - explicit dependencies, keyword-only
    symbols: list[str],
    *,
    interval: BarInterval,
    client: BinanceMarketClient,
    clock: Clock,
    duration: timedelta | None = None,
    lookback: timedelta = timedelta(days=3),
    root: Path | None = None,
    connect: Connect = websockets.connect,
    max_backoff_seconds: float = 60.0,
) -> LiveStats:
    """Record closed candles until ``duration`` passes (forever when None)."""
    root = root or data_dir()
    stats = LiveStats()
    recorder = LiveRecorder(interval, clock, root)
    deadline = clock.now() + duration if duration else None
    url = stream_url(symbols, interval)
    failures = 0

    def time_left() -> float | None:
        return None if deadline is None else (deadline - clock.now()).total_seconds()

    while (left := time_left()) is None or left > 0:
        for symbol in symbols:
            stats.repaired_bars += repair_gaps(
                client, clock, symbol, interval=interval, lookback=lookback, root=root
            )
        try:
            async with connect(url) as ws:
                stats.connections += 1
                failures = 0
                log.info("live_connected", symbols=len(symbols), interval=interval.value)
                while (left := time_left()) is None or left > 0:
                    try:
                        message = await asyncio.wait_for(ws.recv(), timeout=left)
                    except TimeoutError:
                        break
                    stats.messages += 1
                    recorder.handle(str(message))
                    if recorder.pending:
                        stats.closed_bars += recorder.flush()
        except (OSError, websockets.ConnectionClosed, websockets.InvalidHandshake) as exc:
            failures += 1
            stats.errors.append(f"{type(exc).__name__}: {exc}")
            wait = min(max_backoff_seconds, 2**failures) * random.uniform(0.5, 1.0)  # noqa: S311
            log.warning("live_disconnected", error=str(exc), retry_in_s=round(wait, 1))
            left = time_left()
            await asyncio.sleep(wait if left is None else max(0.0, min(wait, left)))
    stats.closed_bars += recorder.flush()
    return stats
