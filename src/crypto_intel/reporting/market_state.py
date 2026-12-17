"""Market state for a set of assets from stored daily candles (shared by UI and reports).

Reuses the same engines as the CLI (features -> scores -> regimes -> snapshot), so
the dashboard and the daily report show exactly what ``ci research snapshot`` prints.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.core.events import BarInterval
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.features.engine import FeatureEngine, FeatureRow
from crypto_intel.intelligence.regimes import RegimeRow, regime_rows
from crypto_intel.intelligence.scores import ScoreParams, ScoreRow, score_rows
from crypto_intel.intelligence.snapshot import MarketStateSnapshot, build_snapshot, with_chain
from crypto_intel.reporting.external_features import attach_external

DAY_SECONDS = 86_400
STALE_AFTER = timedelta(hours=48)  # a daily candle older than this means the data stopped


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
    feats = attach_external([engine.on_bar(b) for b in source.events()], root)
    scored = score_rows(feats, ScoreParams())
    return MarketData(source.frame(), feats, scored, regime_rows(scored))


def days_available(data: MarketData) -> list[str]:
    return sorted({f"{f.open_time:%Y-%m-%d}" for f in data.features})


def snapshot_for(data: MarketData, day: str) -> MarketStateSnapshot:
    rows = with_chain(data.features, data.scores, data.regimes)
    as_of = max(f.available_time for f in data.features if f"{f.open_time:%Y-%m-%d}" == day)
    return build_snapshot(rows, as_of, "1d", DAY_SECONDS, ScoreParams(), day)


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
