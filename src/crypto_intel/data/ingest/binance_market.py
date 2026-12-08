"""Live snapshots from the public Binance REST API: symbol rules and order-book liquidity.

Every snapshot is kept twice: the raw JSON (immutable) and a normalized Parquet table with
``available_time`` = when we received it, so later analysis stays point-in-time.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.core.symbol_rules import SymbolRules, parse_exchange_info, parse_symbol
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.liquidity import LiquiditySnapshot, measure
from crypto_intel.data.storage import atomic_write, data_dir, sha256_bytes, write_raw_once

SOURCE = "binance_api"
# limit -> request weight (spot REST docs, verified 2026-12-08)
DEPTH_STEPS = (100, 1000, 5000)


def _stamp(t: datetime) -> str:
    return t.strftime("%Y%m%dT%H%M%SZ")


def _raw_path(root: Path, kind: str, t: datetime, name: str, payload: bytes) -> Path:
    """Timestamp + content hash: two different answers in the same second never collide."""
    digest = sha256_bytes(payload)[:12]
    return root / "raw" / SOURCE / kind / f"{t:%Y/%m/%d}" / f"{_stamp(t)}_{name}_{digest}.json"


def _table(rows: list[dict[str, Any]], received: datetime) -> pl.DataFrame:
    """Decimals are stored as text so no precision is lost."""
    clean = [{k: (str(v) if isinstance(v, Decimal) else v) for k, v in row.items()} for row in rows]
    return pl.DataFrame(clean).with_columns(
        pl.lit(SOURCE).alias("source"),
        pl.lit(received).cast(pl.Datetime("us", "UTC")).alias("available_time"),
    )


def snapshot_symbol_rules(
    client: BinanceMarketClient, clock: Clock, root: Path | None = None
) -> list[SymbolRules]:
    """Fetch exchangeInfo for every spot symbol (weight 20) and store it."""
    root = root or data_dir()
    payload = client.exchange_info_raw()
    received = clock.now()
    write_raw_once(_raw_path(root, "exchange_info", received, "all", payload), payload)
    rules = parse_exchange_info(json.loads(payload))
    table = _table([asdict(r) for r in rules], received)
    target = root / "normalized" / "symbol_rules" / f"{_stamp(received)}.parquet"
    atomic_write(target, table.write_parquet)
    return rules


@dataclass(frozen=True)
class LiquidityResult:
    snapshot: LiquiditySnapshot | None
    error: str | None = None


def snapshot_liquidity(
    client: BinanceMarketClient,
    clock: Clock,
    symbols: list[str],
    *,
    min_depth_usdt: Decimal,
    root: Path | None = None,
    tag: str = "",
) -> dict[str, LiquidityResult]:
    """Order-book snapshot per symbol. Asks for more levels only when the ±1% band did not
    fit in the first answer and the depth seen so far is below ``min_depth_usdt``."""
    root = root or data_dir()
    results: dict[str, LiquidityResult] = {}
    rows: list[dict[str, Any]] = []
    received = clock.now()
    for symbol in symbols:
        snap: LiquiditySnapshot | None = None
        try:
            for limit in DEPTH_STEPS:
                payload = client.depth_raw(symbol, limit)
                received = clock.now()
                write_raw_once(
                    _raw_path(root, "depth", received, f"{symbol}_{limit}", payload), payload
                )
                snap = measure(symbol, json.loads(payload))
                if not snap.truncated or snap.depth_1pct >= min_depth_usdt:
                    break
        except (ValueError, httpx.HTTPStatusError) as exc:
            results[symbol] = LiquidityResult(None, f"{type(exc).__name__}: {exc}")
            continue
        results[symbol] = LiquidityResult(snap)
        if snap is not None:
            rows.append({**asdict(snap), "depth_1pct": snap.depth_1pct, "fetched_at": received})
    if rows:
        target = root / "normalized" / "liquidity" / f"{_stamp(received)}{tag}.parquet"
        atomic_write(target, _table(rows, received).write_parquet)
    return results


def median_liquidity(
    client: BinanceMarketClient,
    clock: Clock,
    symbols: list[str],
    *,
    min_depth_usdt: Decimal,
    samples: int = 3,
    pause_seconds: float = 5.0,
    root: Path | None = None,
) -> dict[str, LiquidityResult]:
    """Several snapshots a few seconds apart; per symbol keep the reading with the median
    spread. One snapshot can catch a momentary gap in the book."""
    rounds: list[dict[str, LiquidityResult]] = []
    for i in range(samples):
        if i:
            time.sleep(pause_seconds)
        rounds.append(
            snapshot_liquidity(
                client, clock, symbols, min_depth_usdt=min_depth_usdt, root=root, tag=f"_s{i}"
            )
        )
    merged: dict[str, LiquidityResult] = {}
    for symbol in symbols:
        good = [r[symbol] for r in rounds if r[symbol].snapshot is not None]
        if not good:
            merged[symbol] = rounds[-1][symbol]
            continue
        ordered = sorted(good, key=lambda r: r.snapshot.spread_bps if r.snapshot else Decimal(0))
        merged[symbol] = ordered[len(ordered) // 2]
    return merged


def latest_symbol_rules(root: Path | None = None) -> dict[str, SymbolRules]:
    """Rules from the most recent exchangeInfo snapshot (empty if none was taken)."""
    folder = (root or data_dir()) / "raw" / SOURCE / "exchange_info"
    files = sorted(folder.rglob("*_all_*.json"))
    if not files:
        return {}
    data: dict[str, Any] = json.loads(files[-1].read_text(encoding="utf-8"))
    return {s["symbol"]: parse_symbol(s) for s in data.get("symbols", [])}
