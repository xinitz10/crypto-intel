"""Data behind the dashboard (F3.06): plain functions, testable without a browser."""

from __future__ import annotations

import hmac
from datetime import datetime, timedelta

import polars as pl

from crypto_intel.backtest.screening import m1_signals
from crypto_intel.reporting.market_state import (
    DAY_SECONDS,
    STALE_AFTER,
    MarketData,
    days_available,
    freshness,
    load_market,
    snapshot_for,
)
from crypto_intel.strategies.medium.m1_trend import M1Params

__all__ = [
    "DAY_SECONDS",
    "STALE_AFTER",
    "MarketData",
    "days_available",
    "freshness",
    "history_frame",
    "load_market",
    "m1_changes",
    "password_ok",
    "regime_spans",
    "snapshot_for",
]

PASSWORD_ENV = "CI_UI_PASSWORD"  # noqa: S105 - name of the variable, not a password


def password_ok(typed: str, expected: str | None) -> bool:
    """Constant-time check; no password configured means nobody gets in (fail closed)."""
    if not expected or not typed:
        return False
    return hmac.compare_digest(typed.encode(), expected.encode())


def history_frame(data: MarketData, instrument: str) -> pl.DataFrame:
    """One row per day: close, regime, trend and volatility scores."""
    idx = [i for i, f in enumerate(data.features) if f.instrument == instrument]
    closes = {
        r["open_time"]: float(r["close"])
        for r in data.bars.filter(pl.col("instrument_id") == instrument)
        .select("open_time", "close")
        .iter_rows(named=True)
    }

    def score(i: int, dim: str) -> float | None:
        d = data.scores[i].dimensions[dim]
        return None if d is None else d.score

    return pl.DataFrame(
        {
            "date": [data.features[i].open_time for i in idx],
            "close": [closes.get(data.features[i].open_time) for i in idx],
            "regime": [data.regimes[i].regime for i in idx],
            "trend": [score(i, "trend") for i in idx],
            "volatility": [score(i, "volatility") for i in idx],
        },
        schema={
            "date": pl.Datetime("us", "UTC"),
            "close": pl.Float64,
            "regime": pl.String,
            "trend": pl.Float64,
            "volatility": pl.Float64,
        },
    )


def regime_spans(history: pl.DataFrame) -> pl.DataFrame:
    """Consecutive days with the same regime as [start, end) spans, for chart shading."""
    rows: list[dict[str, object]] = []
    cur: str | None = None
    start: datetime | None = None
    last: datetime | None = None
    for d, r in history.select("date", "regime").iter_rows():
        if r != cur:
            if cur is not None and start is not None and last is not None:
                rows.append({"start": start, "end": last + timedelta(days=1), "regime": cur})
            cur, start = r, d
        last = d
    if cur is not None and start is not None and last is not None:
        rows.append({"start": start, "end": last + timedelta(days=1), "regime": cur})
    return pl.DataFrame(
        rows,
        schema={
            "start": pl.Datetime("us", "UTC"),
            "end": pl.Datetime("us", "UTC"),
            "regime": pl.String,
        },
    )


def m1_changes(data: MarketData, instrument: str) -> pl.DataFrame:
    """Days the research strategy M1 switched to long ('entrada') or to flat ('saída').

    Marked on the day the signal is known; a simulated order would fill on the next
    day's open. Research signals, not orders.
    """
    bars = data.bars.filter(pl.col("instrument_id") == instrument)
    sig = m1_signals(bars, M1Params()).sort("open_time")
    prev = pl.col("long").shift(1)
    return (
        sig.with_columns(
            kind=pl.when(pl.col("long") & ~prev.fill_null(value=False))
            .then(pl.lit("entrada"))
            .when(~pl.col("long") & prev.fill_null(value=False))
            .then(pl.lit("saída"))
        )
        .filter(pl.col("kind").is_not_null())
        .join(bars.select("open_time", "close"), on="open_time", how="left")
        .select(
            pl.col("open_time").alias("date"),
            pl.col("close").cast(pl.Float64),
            "kind",
        )
    )
