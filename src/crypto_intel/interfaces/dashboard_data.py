"""Data behind the dashboard (F3.06): plain functions, testable without a browser.

Everything here reads stored candles and reuses the same engines as the CLI
(features -> scores -> regimes -> snapshot), so the dashboard shows exactly what
``ci research snapshot`` and ``ci research regimes`` print.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.backtest.screening import m1_signals
from crypto_intel.core.events import BarInterval
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.features.engine import FeatureEngine, FeatureRow
from crypto_intel.intelligence.regimes import RegimeRow, regime_rows
from crypto_intel.intelligence.scores import ScoreParams, ScoreRow, score_rows
from crypto_intel.intelligence.snapshot import MarketStateSnapshot, build_snapshot, with_chain
from crypto_intel.strategies.medium.m1_trend import M1Params

PASSWORD_ENV = "CI_UI_PASSWORD"  # noqa: S105 - name of the variable, not a password
DAY_SECONDS = 86_400
STALE_AFTER = timedelta(hours=48)  # a daily candle older than this means the data stopped


def password_ok(typed: str, expected: str | None) -> bool:
    """Constant-time check; no password configured means nobody gets in (fail closed)."""
    if not expected or not typed:
        return False
    return hmac.compare_digest(typed.encode(), expected.encode())


@dataclass(frozen=True)
class MarketData:
    bars: pl.DataFrame
    features: list[FeatureRow]
    scores: list[ScoreRow]
    regimes: list[RegimeRow]


def load_market(
    instruments: list[str], end: datetime | None = None, root: Path | None = None
) -> MarketData:
    """Daily candles up to ``end`` (exclusive) and everything computed from them."""
    stop = end or datetime(2100, 1, 1, tzinfo=UTC)
    source = HistoricalBarSource(
        instruments, BarInterval.D1, datetime(2010, 1, 1, tzinfo=UTC), stop, root=root
    )
    engine = FeatureEngine()
    feats = [engine.on_bar(b) for b in source.events()]
    scored = score_rows(feats, ScoreParams())
    return MarketData(source.frame(), feats, scored, regime_rows(scored))


def days_available(data: MarketData) -> list[str]:
    return sorted({f"{f.open_time:%Y-%m-%d}" for f in data.features})


def snapshot_for(data: MarketData, day: str) -> MarketStateSnapshot:
    rows = with_chain(data.features, data.scores, data.regimes)
    as_of = max(f.available_time for f in data.features if f"{f.open_time:%Y-%m-%d}" == day)
    return build_snapshot(rows, as_of, "1d", DAY_SECONDS, ScoreParams(), day)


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


def freshness(data: MarketData, instruments: list[str], now: datetime) -> pl.DataFrame:
    """Last stored daily candle per asset and whether the data looks stale."""
    rows: list[dict[str, object]] = []
    for inst in instruments:
        mine = data.bars.filter(pl.col("instrument_id") == inst)
        if mine.is_empty():
            rows.append({"ativo": inst, "ultima_vela": None, "horas": None, "status": "sem dados"})
            continue
        last_open = mine["open_time"].max()
        avail = mine["available_time"].max()
        if not isinstance(last_open, datetime) or not isinstance(avail, datetime):
            continue
        age = now - avail
        rows.append(
            {
                "ativo": inst,
                "ultima_vela": f"{last_open:%Y-%m-%d}",
                "horas": round(age.total_seconds() / 3600, 1),
                "status": (
                    "data no futuro (confira o relógio)"
                    if age < timedelta(0)
                    else "atrasado"
                    if age > STALE_AFTER
                    else "em dia"
                ),
            }
        )
    return pl.DataFrame(
        rows,
        schema={
            "ativo": pl.String,
            "ultima_vela": pl.String,
            "horas": pl.Float64,
            "status": pl.String,
        },
    )
