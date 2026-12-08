"""Data-quality checks on normalized bars (SPEC §6.2 "Qualidade").

Structural problems (duplicate or out-of-order timestamps, inconsistent OHLC, misaligned
bars) are already rejected during normalization. These checks look for problems that are
valid by structure but suspicious by content:

- gaps: missing bars; a gap shared by many symbols at once is a venue-wide halt;
- price spikes: a return far outside the symbol's recent behaviour; when the next bar gives
  most of it back, it is flagged as a possible bad tick;
- frozen feed: several bars in a row with no trades and a flat price;
- volume without price: a huge volume spike while the price barely moves, a common
  footprint of wash trading.

All thresholds live in ``QualityConfig`` and are reported with each finding. Findings are
facts to review, not automatic deletions: the raw data is never changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import polars as pl
from pydantic import BaseModel, ConfigDict, Field

from crypto_intel.core.market import BarInterval
from crypto_intel.data.normalize.klines import find_gaps


class QualityConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window_bars: int = Field(default=168, gt=10)  # 7 days of 1h bars
    spike_min_return: float = Field(default=0.08, gt=0)  # |log return| of at least 8%
    spike_mad_multiple: float = Field(default=20.0, gt=1)  # ... and 20x the usual move
    bad_tick_reversal: float = Field(default=0.8, gt=0, le=1)  # next bar gives back 80%
    frozen_min_bars: int = Field(default=3, gt=1)
    volume_spike_multiple: float = Field(default=30.0, gt=1)
    volume_spike_max_return: float = Field(default=0.002, gt=0)  # price moved < 0.2%
    halt_min_symbols: int = Field(default=5, gt=1)  # same gap in >= 5 symbols = halt


ISSUE_SCHEMA: dict[str, pl.DataType] = {
    "instrument_id": pl.String(),
    "check": pl.String(),
    "start": pl.Datetime("us", "UTC"),
    "end": pl.Datetime("us", "UTC"),
    "bars": pl.Int64(),
    "detail": pl.String(),
}

CHECK_GAP = "lacuna"
CHECK_HALT = "parada geral da exchange"
CHECK_SPIKE = "salto de preço extremo"
CHECK_BAD_TICK = "pico que volta logo depois (bad tick ou pump-and-dump)"
CHECK_FROZEN = "feed congelado / sem negócios"
CHECK_VOLUME = "volume alto sem movimento de preço"
CHECK_MARKET_MOVE = "movimento forte do mercado inteiro"


@dataclass(frozen=True)
class Issue:
    instrument_id: str
    check: str
    start: datetime
    end: datetime
    bars: int
    detail: str


def _issues(rows: list[Issue]) -> pl.DataFrame:
    return pl.DataFrame(
        [(i.instrument_id, i.check, i.start, i.end, i.bars, i.detail) for i in rows],
        schema=ISSUE_SCHEMA,
        orient="row",
    )


def gap_issues(bars: pl.DataFrame, interval: BarInterval) -> list[Issue]:
    inst = str(bars.item(0, "instrument_id")) if bars.height else ""
    return [
        Issue(inst, CHECK_GAP, row["gap_start"], row["gap_end"], row["missing_bars"], "")
        for row in find_gaps(bars, interval).iter_rows(named=True)
    ]


def _with_returns(bars: pl.DataFrame, cfg: QualityConfig) -> pl.DataFrame:
    w = cfg.window_bars
    return (
        bars.sort("open_time")
        .with_columns(
            (pl.col("close") / pl.col("close").shift(1)).log().alias("ret"),
        )
        .with_columns(
            # median absolute move over the previous window (robust to the spike itself)
            pl.col("ret").abs().shift(1).rolling_median(w, min_samples=w // 2).alias("mad"),
            pl.col("ret").shift(-1).alias("next_ret"),
            pl.col("quote_volume").shift(1).rolling_median(w, min_samples=w // 2).alias("vol_med"),
        )
    )


def spike_issues(bars: pl.DataFrame, cfg: QualityConfig) -> list[Issue]:
    df = _with_returns(bars, cfg).filter(
        (pl.col("ret").abs() >= cfg.spike_min_return)
        & (pl.col("mad") > 0)
        & (pl.col("ret").abs() >= cfg.spike_mad_multiple * pl.col("mad"))
    )
    found: list[Issue] = []
    for row in df.iter_rows(named=True):
        ret, nxt = float(row["ret"]), row["next_ret"]
        reverted = nxt is not None and -float(nxt) / ret >= cfg.bad_tick_reversal
        detail = (
            f"variação {ret:+.1%} em 1 candle ({abs(ret) / float(row['mad']):.0f}x o normal)"
            + (f"; candle seguinte {float(nxt):+.1%}" if nxt is not None else "")
        )
        found.append(
            Issue(
                str(row["instrument_id"]),
                CHECK_BAD_TICK if reverted else CHECK_SPIKE,
                row["open_time"],
                row["open_time"],
                1,
                detail,
            )
        )
    return found


def frozen_issues(bars: pl.DataFrame, cfg: QualityConfig) -> list[Issue]:
    flat = bars.sort("open_time").with_columns(
        (
            (pl.col("trades") == 0)
            & (pl.col("high") == pl.col("low"))
            & (pl.col("open") == pl.col("close"))
        ).alias("flat")
    )
    runs = (
        flat.with_columns((pl.col("flat") != pl.col("flat").shift(1)).cum_sum().alias("run"))
        .filter(pl.col("flat"))
        .group_by("run")
        .agg(
            pl.col("instrument_id").first(),
            pl.col("open_time").min().alias("start"),
            pl.col("open_time").max().alias("end"),
            pl.len().alias("bars"),
        )
        .filter(pl.col("bars") >= cfg.frozen_min_bars)
        .sort("start")
    )
    return [
        Issue(
            str(r["instrument_id"]),
            CHECK_FROZEN,
            r["start"],
            r["end"],
            int(r["bars"]),
            "preço parado e nenhum negócio",
        )
        for r in runs.iter_rows(named=True)
    ]


def volume_issues(bars: pl.DataFrame, cfg: QualityConfig) -> list[Issue]:
    df = _with_returns(bars, cfg).filter(
        (pl.col("vol_med") > 0)
        & (pl.col("quote_volume") >= cfg.volume_spike_multiple * pl.col("vol_med"))
        & (((pl.col("high") / pl.col("low")) - 1) <= cfg.volume_spike_max_return)
    )
    return [
        Issue(
            str(r["instrument_id"]),
            CHECK_VOLUME,
            r["open_time"],
            r["open_time"],
            1,
            f"volume {float(r['quote_volume']) / float(r['vol_med']):.0f}x o normal, "
            f"faixa de preço {float(r['high']) / float(r['low']) - 1:.2%}",
        )
        for r in df.iter_rows(named=True)
    ]


def check_bars(bars: pl.DataFrame, interval: BarInterval, cfg: QualityConfig) -> pl.DataFrame:
    """All findings for one instrument's bars."""
    if bars.is_empty():
        return pl.DataFrame(schema=ISSUE_SCHEMA)
    rows = (
        gap_issues(bars, interval)
        + spike_issues(bars, cfg)
        + frozen_issues(bars, cfg)
        + volume_issues(bars, cfg)
    )
    return _issues(rows)


def classify_shared_events(issues: pl.DataFrame, cfg: QualityConfig) -> pl.DataFrame:
    """Events seen in many symbols at the same moment are about the market, not the data:
    a shared gap is a venue-wide halt; a shared price spike is a real market move."""
    if issues.is_empty():
        return issues
    family = (
        pl.when(pl.col("check") == CHECK_GAP)
        .then(pl.lit("gap"))
        .when(pl.col("check").is_in([CHECK_SPIKE, CHECK_BAD_TICK]))
        .then(pl.lit("spike"))
        .otherwise(pl.lit("other"))
    )
    tagged = issues.with_columns(family.alias("family"))
    shared = (
        tagged.filter(pl.col("family") != "other")
        .group_by("family", "start")
        .agg(pl.col("instrument_id").n_unique().alias("symbols"))
        .filter(pl.col("symbols") >= cfg.halt_min_symbols)
    )
    joined = tagged.join(shared, on=["family", "start"], how="left")
    is_shared = pl.col("symbols").is_not_null()
    return joined.select(
        pl.col("instrument_id"),
        pl.when(is_shared & (pl.col("family") == "gap"))
        .then(pl.lit(CHECK_HALT))
        .when(is_shared & (pl.col("family") == "spike"))
        .then(pl.lit(CHECK_MARKET_MOVE))
        .otherwise(pl.col("check"))
        .alias("check"),
        pl.col("start"),
        pl.col("end"),
        pl.col("bars"),
        pl.when(is_shared & (pl.col("family") == "gap"))
        .then(pl.format("mesma lacuna em {} moedas", pl.col("symbols")))
        .when(is_shared)
        .then(pl.format("{}; {} moedas no mesmo candle", pl.col("detail"), pl.col("symbols")))
        .otherwise(pl.col("detail"))
        .alias("detail"),
    )
