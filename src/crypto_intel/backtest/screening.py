"""Vectorised screening (F2.15): whole-period signals and a rough P&L in a few Polars passes.

Screening is for ranking ideas quickly. It is *not* the backtest: it holds an equal
weight per instrument while the signal is LONG (no risk sizing, no band, no exchange
rules) and charges a flat cost per unit of turnover. Anything that looks good here
must then go through ``run_strategy``. The parity test guarantees that the signals
computed here are exactly the ones the event-driven strategy emits.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise

import polars as pl

from crypto_intel.core.events import Direction
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.strategies.medium.m1_trend import DAYS_PER_YEAR, M1Params, M1Trend


def m1_signals(bars: pl.DataFrame, params: M1Params) -> pl.DataFrame:
    """One row per bar after the warm-up: the M1 direction, score and stop.

    Columns: instrument_id, open_time, available_time, long, score, stop, vol.
    """
    p = params
    prev = pl.col("close").shift(1).over("instrument_id")
    tr = pl.max_horizontal(
        pl.col("high") - pl.col("low"),
        (pl.col("high") - prev).abs(),
        (pl.col("low") - prev).abs(),
    )
    signs = [
        pl.when(pl.col("close") > pl.col("close").shift(n).over("instrument_id"))
        .then(1.0)
        .otherwise(-1.0)
        for n in p.lookbacks
    ]
    log_ret = (pl.col("close") / prev).log()
    out = (
        bars.sort("instrument_id", "open_time")
        .with_columns(
            tr=pl.when(prev.is_null()).then(pl.col("high") - pl.col("low")).otherwise(tr),
            n=pl.int_range(pl.len()).over("instrument_id"),
            score=pl.sum_horizontal(signs) / len(p.lookbacks),
            vol=log_ret.rolling_std(p.vol_window).over("instrument_id") * math.sqrt(DAYS_PER_YEAR),
        )
        .with_columns(atr=pl.col("tr").rolling_mean(p.atr_window).over("instrument_id"))
        .with_columns(stop=pl.col("close") - float(p.atr_mult) * pl.col("atr"))
        .filter(pl.col("n") >= p.warmup - 1)
        .with_columns(long=(pl.col("score") > 0) & (pl.col("stop") > 0))
    )
    return out.select(
        "instrument_id", "open_time", "available_time", "long", "score", "stop", "vol"
    )


@dataclass(frozen=True)
class ScreenResult:
    times: list[datetime]
    equity: list[float]  # starts at 1.0
    turnover: float  # sum of |weight change|
    exposure: float  # average fraction invested
    changes: int  # number of position changes, all instruments


def screen_m1(bars: pl.DataFrame, params: M1Params, cost_per_side: float) -> ScreenResult:
    """Equal weight per instrument while LONG; decided at a close, held from the next open.

    The return of bar k is ``open[k+1] / open[k] - 1`` with the position decided at the
    close of bar k-1, so no bar's own close is used to trade on it.
    """
    signals = m1_signals(bars, params).select("instrument_id", "open_time", "long")
    count = bars["instrument_id"].n_unique()
    df = (
        bars.sort("instrument_id", "open_time")
        .join(signals, on=["instrument_id", "open_time"], how="left")
        .with_columns(
            weight=pl.col("long").fill_null(False).cast(pl.Float64) / count,
            ret=(pl.col("open").shift(-1) / pl.col("open") - 1).over("instrument_id"),
        )
        .with_columns(held=pl.col("weight").shift(1).over("instrument_id").fill_null(0.0))
        .with_columns(
            trade=(pl.col("held") - pl.col("held").shift(1).over("instrument_id"))
            .fill_null(pl.col("held"))
            .abs()
        )
        .with_columns(
            contrib=pl.col("held") * pl.col("ret").fill_null(0.0) - pl.col("trade") * cost_per_side
        )
    )
    per_time = (
        df.group_by("open_time")
        .agg(pl.col("contrib").sum(), pl.col("held").sum(), pl.col("trade").sum())
        .sort("open_time")
    )
    equity = [1.0]
    for r in per_time["contrib"]:
        equity.append(equity[-1] * (1 + float(r)))
    times: list[datetime] = per_time["open_time"].to_list()
    return ScreenResult(
        times=times,
        equity=equity[1:],
        turnover=float(per_time["trade"].sum()),
        exposure=float(per_time["held"].mean() or 0.0),  # pyright: ignore[reportArgumentType]
        changes=int((df["trade"] > 0).sum()),
    )


@dataclass(frozen=True)
class Parity:
    engine_signals: int
    screen_signals: int
    mismatches: list[str]

    @property
    def ok(self) -> bool:
        return not self.mismatches and self.engine_signals == self.screen_signals


STOP_TOLERANCE = 1e-9  # relative; the engine works in Decimal, screening in float


def m1_parity(source: HistoricalBarSource, params: M1Params, limit: int = 5) -> Parity:
    """Run the event-driven M1 and the screening side by side; list where they differ."""
    strategy = M1Trend(params=params)
    engine = [s for bar in source.events() for s in strategy.on_bar(bar)]
    screen = m1_signals(source.frame(), params)
    rows = {(str(r["instrument_id"]), r["open_time"]): r for r in screen.iter_rows(named=True)}
    problems: list[str] = []
    for sig in engine:
        open_time = _open_time(sig.event_id)
        row = rows.get((sig.instrument, open_time))
        where = f"{sig.instrument} {open_time:%Y-%m-%d %H:%M}"
        if row is None:
            problems.append(f"{where}: sinal só no simulador")
            continue
        long = sig.direction is Direction.LONG
        if bool(row["long"]) != long:
            problems.append(f"{where}: simulador {sig.direction.value}, triagem {row['long']}")
        elif long and sig.invalidation_price is not None:
            stop = float(sig.invalidation_price)
            if abs(stop - float(row["stop"])) > STOP_TOLERANCE * abs(stop):
                problems.append(f"{where}: saída {stop} contra {row['stop']}")
        if sig.available_time != row["available_time"]:
            problems.append(f"{where}: horário de disponibilidade diferente")
    return Parity(
        len(engine),
        screen.height,
        problems[:limit]
        + ([f"... e mais {len(problems) - limit}"] if len(problems) > limit else []),
    )


def _open_time(event_id: str) -> datetime:
    stamp = event_id.rsplit(":", 1)[1]
    return datetime.strptime(stamp, "%Y%m%d%H%M").replace(tzinfo=UTC)


def screen_matrix(
    bars: pl.DataFrame, variations: Sequence[M1Params], cost_per_side: float, start: datetime
) -> tuple[list[datetime], list[list[float]]]:
    """Daily returns of every variation from ``start`` on: ``matrix[t][j]``."""
    curves = [screen_m1(bars, v, cost_per_side) for v in variations]
    times = curves[0].times
    keep = [i for i, t in enumerate(times) if t >= start]
    columns: list[list[float]] = []
    for c in curves:
        eq = [c.equity[i] for i in keep]
        columns.append([b / a - 1 for a, b in pairwise(eq)])
    rows = [list(r) for r in zip(*columns, strict=True)]
    return [times[i] for i in keep[1:]], rows
