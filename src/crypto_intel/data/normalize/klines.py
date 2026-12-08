"""Normalize Binance kline archives into the typed bar schema.

Point-in-time rule (ARCHITECTURE §4.2): a bar becomes known when it closes, plus a
small delivery latency. ``available_time = open_time + interval + latency``.

Binance changed spot kline timestamps from milliseconds to microseconds starting with
2025-01 archives; both are handled by magnitude.
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import ensure_utc
from crypto_intel.core.logging import get_logger
from crypto_intel.core.market import BarInterval
from crypto_intel.data.normalize.common import epoch_to_utc, read_zip_csv_bytes

DEFAULT_AVAILABILITY_LATENCY = timedelta(seconds=2)

RAW_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "trades",
    "taker_buy_base_volume",
    "taker_buy_quote_volume",
    "ignore",
]

BAR_SCHEMA: dict[str, pl.DataType] = {
    "source": pl.String(),
    "instrument_id": pl.String(),
    "interval": pl.String(),
    "open_time": pl.Datetime("us", "UTC"),
    "event_time": pl.Datetime("us", "UTC"),
    "available_time": pl.Datetime("us", "UTC"),
    "ingest_time": pl.Datetime("us", "UTC"),
    "open": pl.Float64(),
    "high": pl.Float64(),
    "low": pl.Float64(),
    "close": pl.Float64(),
    "volume": pl.Float64(),
    "quote_volume": pl.Float64(),
    "trades": pl.Int64(),
    "taker_buy_base_volume": pl.Float64(),
    "taker_buy_quote_volume": pl.Float64(),
}


class BarValidationError(ValueError):
    """Normalized bars violate a structural invariant."""


def read_kline_zip(path: Path) -> pl.DataFrame:
    """Read the single CSV inside a Binance kline ZIP (with or without a header row)."""
    content = read_zip_csv_bytes(path)
    has_header = content[:9].decode("ascii", errors="ignore").startswith("open_time")
    return pl.read_csv(
        io.BytesIO(content),
        has_header=has_header,
        new_columns=RAW_COLUMNS,
        schema_overrides={"open_time": pl.Int64, "close_time": pl.Int64, "trades": pl.Int64},
    )


def normalize_klines(
    raw: pl.DataFrame,
    *,
    source: str,
    instrument_id: str,
    interval: BarInterval,
    ingest_time: datetime,
    latency: timedelta = DEFAULT_AVAILABILITY_LATENCY,
) -> pl.DataFrame:
    """Convert raw kline rows to the normalized bar schema and validate them.

    Rows repeated byte-for-byte are dropped (seen in AXSUSDT-1d-2026-02). Rows that share an
    ``open_time`` but differ in any value still fail validation.
    """
    ingest_time = ensure_utc(ingest_time)
    deduped = raw.unique(maintain_order=True)
    if deduped.height < raw.height:
        get_logger("normalize").warning(
            "kline_exact_duplicates_dropped",
            instrument_id=instrument_id,
            interval=interval.value,
            rows=raw.height - deduped.height,
        )
    bars = deduped.select(
        pl.lit(source).alias("source"),
        pl.lit(instrument_id).alias("instrument_id"),
        pl.lit(interval.value).alias("interval"),
        epoch_to_utc("open_time").alias("open_time"),
        (epoch_to_utc("open_time") + interval.duration).alias("event_time"),
        (epoch_to_utc("open_time") + interval.duration + latency).alias("available_time"),
        pl.lit(ingest_time).cast(pl.Datetime("us", "UTC")).alias("ingest_time"),
        *[
            pl.col(c).cast(pl.Float64)
            for c in ("open", "high", "low", "close", "volume", "quote_volume")
        ],
        pl.col("trades").cast(pl.Int64),
        pl.col("taker_buy_base_volume").cast(pl.Float64),
        pl.col("taker_buy_quote_volume").cast(pl.Float64),
    ).sort("open_time")
    validate_bars(bars, interval)
    return bars


def validate_bars(bars: pl.DataFrame, interval: BarInterval) -> None:
    """Structural checks that must always hold. Gaps are reported, not raised."""
    if dict(bars.schema) != BAR_SCHEMA:
        raise BarValidationError(f"schema mismatch: {bars.schema}")
    if bars.is_empty():
        return
    if bars["open_time"].is_duplicated().any():
        raise BarValidationError("duplicate open_time")
    bad_ohlc = bars.filter(
        (pl.col("high") < pl.max_horizontal("open", "close", "low"))
        | (pl.col("low") > pl.min_horizontal("open", "close", "high"))
        | (pl.min_horizontal("open", "high", "low", "close") <= 0)
        | (pl.col("volume") < 0)
    )
    if not bad_ohlc.is_empty():
        raise BarValidationError(f"{bad_ohlc.height} bars with inconsistent OHLCV")
    step = interval.duration
    misaligned = bars.filter(
        (pl.col("open_time").dt.epoch("us") % int(step.total_seconds() * 1_000_000)) != 0
    )
    if not misaligned.is_empty():
        raise BarValidationError(f"{misaligned.height} bars not aligned to {interval.value}")


def find_gaps(bars: pl.DataFrame, interval: BarInterval) -> pl.DataFrame:
    """Return gaps as rows of ``(gap_start, gap_end, missing_bars)``."""
    step = interval.duration
    diffs = bars.select(
        pl.col("open_time").shift(1).alias("prev"),
        pl.col("open_time").alias("curr"),
    ).filter(pl.col("prev").is_not_null() & ((pl.col("curr") - pl.col("prev")) > step))
    return diffs.select(
        (pl.col("prev") + step).alias("gap_start"),
        pl.col("curr").alias("gap_end"),
        ((pl.col("curr") - pl.col("prev")) / step - 1).cast(pl.Int64).alias("missing_bars"),
    )


def raw_klines_frame(rows: list[list[object]]) -> pl.DataFrame:
    """REST ``/api/v3/klines`` rows (12 fields, same order as the archives) as a raw frame."""
    if not rows:
        return pl.DataFrame(schema=dict.fromkeys(RAW_COLUMNS, pl.String()))
    frame = pl.DataFrame(
        [[str(v) for v in row[:12]] for row in rows], schema=RAW_COLUMNS, orient="row"
    )
    return frame.with_columns(
        pl.col("open_time").cast(pl.Int64),
        pl.col("close_time").cast(pl.Int64),
        pl.col("trades").cast(pl.Int64),
    )


def ws_kline_to_row(k: dict[str, object]) -> list[object]:
    """The ``k`` object of a WebSocket kline event, in the archive column order.

    Fields verified 2026-12-08: t start, T close, o/h/l/c prices, v base volume, n trades,
    q quote volume, V/Q taker buy base/quote volume, x = candle closed.
    """
    return [
        k["t"],
        k["o"],
        k["h"],
        k["l"],
        k["c"],
        k["v"],
        k["T"],
        k["q"],
        k["n"],
        k["V"],
        k["Q"],
        "0",
    ]
