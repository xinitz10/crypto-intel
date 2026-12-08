"""Normalize USD-M perpetual analysis data: funding rates and 5-minute metrics.

These are analysis inputs only (the project trades spot). Point-in-time rules:

- Funding: ``event_time`` = settlement time (``calc_time``); the realized rate is known at
  settlement, so ``available_time = event_time + latency``.
- Metrics: ``create_time`` labels a 5-minute statistics window. We conservatively assume the
  value is only known when the window ends: ``available_time = create_time + 5 min + latency``.

Empty or quoted-empty fields and zero open interest (seen in real 2023 archives) become
null, never 0 or a filled value: downstream features must treat null as "unknown".

Metrics column meanings follow Binance's futures statistics endpoints. The mapping from the
archive's column names is our interpretation (marked in docs/DATA_SOURCES.md) and is kept
next to the original names.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import ensure_utc
from crypto_intel.data.normalize.common import epoch_to_utc, read_zip_csv

DEFAULT_LATENCY = timedelta(seconds=2)
METRICS_WINDOW = timedelta(minutes=5)

FUNDING_SCHEMA: dict[str, pl.DataType] = {
    "source": pl.String(),
    "instrument_id": pl.String(),
    "event_time": pl.Datetime("us", "UTC"),
    "available_time": pl.Datetime("us", "UTC"),
    "ingest_time": pl.Datetime("us", "UTC"),
    "funding_rate": pl.Float64(),
    "funding_interval_hours": pl.Int64(),
}

# archive column -> normalized column
METRICS_COLUMNS: dict[str, str] = {
    "sum_open_interest": "open_interest",
    "sum_open_interest_value": "open_interest_value_usd",
    "count_toptrader_long_short_ratio": "top_trader_account_ls_ratio",
    "sum_toptrader_long_short_ratio": "top_trader_position_ls_ratio",
    "count_long_short_ratio": "global_account_ls_ratio",
    "sum_taker_long_short_vol_ratio": "taker_buy_sell_volume_ratio",
}

METRICS_SCHEMA: dict[str, pl.DataType] = {
    "source": pl.String(),
    "instrument_id": pl.String(),
    "event_time": pl.Datetime("us", "UTC"),
    "available_time": pl.Datetime("us", "UTC"),
    "ingest_time": pl.Datetime("us", "UTC"),
    **{name: pl.Float64() for name in METRICS_COLUMNS.values()},
}


class DerivativesValidationError(ValueError):
    """Normalized derivatives data violates a structural invariant."""


def normalize_funding(
    path: Path,
    *,
    source: str,
    instrument_id: str,
    ingest_time: datetime,
    latency: timedelta = DEFAULT_LATENCY,
) -> pl.DataFrame:
    raw = read_zip_csv(path, schema_overrides={"calc_time": pl.Int64()})
    event = epoch_to_utc("calc_time")
    df = raw.select(
        pl.lit(source).alias("source"),
        pl.lit(instrument_id).alias("instrument_id"),
        event.alias("event_time"),
        (event + latency).alias("available_time"),
        pl.lit(ensure_utc(ingest_time)).cast(pl.Datetime("us", "UTC")).alias("ingest_time"),
        pl.col("last_funding_rate").cast(pl.Float64).alias("funding_rate"),
        pl.col("funding_interval_hours").cast(pl.Int64),
    ).sort("event_time")
    _validate(df, FUNDING_SCHEMA)
    if not df.filter(pl.col("funding_interval_hours") <= 0).is_empty():
        raise DerivativesValidationError("non-positive funding interval")
    return df


def normalize_metrics(
    path: Path,
    *,
    source: str,
    instrument_id: str,
    ingest_time: datetime,
    latency: timedelta = DEFAULT_LATENCY,
) -> pl.DataFrame:
    raw = read_zip_csv(path)
    event = (
        pl.col("create_time")
        .str.to_datetime("%Y-%m-%d %H:%M:%S", time_unit="us")
        .dt.replace_time_zone("UTC")
    )
    df = raw.select(
        pl.lit(source).alias("source"),
        pl.lit(instrument_id).alias("instrument_id"),
        event.alias("event_time"),
        (event + METRICS_WINDOW + latency).alias("available_time"),
        pl.lit(ensure_utc(ingest_time)).cast(pl.Datetime("us", "UTC")).alias("ingest_time"),
        *[_float_or_null(src).alias(dst) for src, dst in METRICS_COLUMNS.items()],
    ).sort("event_time")
    # A zero open interest on a listed perpetual is a bad record (seen in real archives,
    # e.g. 2023-08-09 02:35 written as 0E-8 with empty ratios): mark unknown, never 0.
    df = df.with_columns(
        pl.when(pl.col(c) > 0).then(pl.col(c)).otherwise(None).alias(c)
        for c in ("open_interest", "open_interest_value_usd")
    )
    _validate(df, METRICS_SCHEMA)
    if not df.filter(pl.col("open_interest") < 0).is_empty():
        raise DerivativesValidationError("negative open interest")
    return df


def _float_or_null(column: str) -> pl.Expr:
    """Parse a numeric column where empty or quoted-empty fields mean "unknown"."""
    text = pl.col(column).cast(pl.String).str.strip_chars().str.strip_chars('"')
    return pl.when(text == "").then(None).otherwise(text).cast(pl.Float64)


def _validate(df: pl.DataFrame, schema: dict[str, pl.DataType]) -> None:
    if dict(df.schema) != schema:
        raise DerivativesValidationError(f"schema mismatch: {df.schema}")
    if df["event_time"].is_duplicated().any():
        raise DerivativesValidationError("duplicate event_time")


def find_time_gaps(df: pl.DataFrame, expected_step: timedelta) -> pl.DataFrame:
    """Gaps where consecutive ``event_time`` values are more than 1.5 steps apart.

    The tolerance absorbs small timestamp jitter (funding ``calc_time`` is a few ms after
    the hour).
    """
    tolerance = expected_step * 1.5
    return (
        df.select(pl.col("event_time").shift(1).alias("prev"), pl.col("event_time").alias("curr"))
        .filter(pl.col("prev").is_not_null() & ((pl.col("curr") - pl.col("prev")) > tolerance))
        .select(
            pl.col("prev").alias("last_before_gap"),
            pl.col("curr").alias("first_after_gap"),
            ((pl.col("curr") - pl.col("prev")) / expected_step - 1)
            .round(0)
            .cast(pl.Int64)
            .alias("missing_points"),
        )
    )
