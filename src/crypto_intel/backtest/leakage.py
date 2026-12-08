"""Anti-leakage test (F2.14): the future must not change the past.

A backtest leaks when a decision at time T uses something only known after T. The
check: run the same backtest twice, once on the real bars and once with every bar
that opens at or after a cutoff replaced by random prices. Every order decided, every
fill executed and every equity point up to the cutoff must be identical. A second
check makes sure the scramble really changed the run after the cutoff, otherwise the
test would prove nothing.

This catches look-ahead anywhere in the chain (data source, strategy, sizing, risk,
simulator), because it only looks at what comes out.
"""

from __future__ import annotations

import math
import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

import polars as pl

from crypto_intel.core.events import Fill, OrderIntent
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.reporting.metrics import EquityPoint

PRICE_COLUMNS = ("open", "high", "low", "close")
_TIME = re.compile(r'"available_time":"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})')


@dataclass(frozen=True)
class Trace:
    """What a backtest did: orders decided, fills, equity curve."""

    intents: Sequence[OrderIntent]
    fills: Sequence[Fill]
    curve: Sequence[EquityPoint]

    def until(self, cutoff: datetime) -> tuple[list[str], list[str], list[tuple[datetime, float]]]:
        """Everything already decided or known at ``cutoff``, in comparable form."""
        return (
            [i.model_dump_json() for i in self.intents if i.available_time <= cutoff],
            [f.model_dump_json() for f in self.fills if f.available_time <= cutoff],
            [(p.time, round(p.equity, 6)) for p in self.curve if p.time <= cutoff],
        )


@dataclass(frozen=True)
class LeakResult:
    cutoff: datetime
    same_past: bool
    future_changed: bool
    detail: str

    @property
    def ok(self) -> bool:
        return self.same_past and self.future_changed


class FrameBarSource(HistoricalBarSource):
    """A HistoricalBarSource that replays a given table instead of reading the disk."""

    def __init__(self, base: HistoricalBarSource, table: pl.DataFrame) -> None:
        super().__init__(base.instruments, base.interval, base.start, base.end, base.root)
        self._table = table

    def frame(self) -> pl.DataFrame:
        return self._table


def scramble_after(table: pl.DataFrame, cutoff: datetime, seed: int) -> pl.DataFrame:
    """Bars opening at or after ``cutoff`` get a different, random price path.

    Each instrument's prices are multiplied by its own random walk (about 1% per bar)
    that starts at 1 at the cutoff, so OHLC stays consistent and there are no absurd
    jumps; volume is scaled by random noise. Bars before the cutoff are untouched.
    """
    rng = random.Random(seed)  # noqa: S311 - test noise, not security
    level: dict[str, float] = {}
    factors: list[float] = []
    vol: list[float] = []
    for inst, opened in zip(
        table["instrument_id"].to_list(), table["open_time"].to_list(), strict=True
    ):
        if opened < cutoff:
            factors.append(1.0)
            vol.append(1.0)
            continue
        level[inst] = level.get(inst, 1.0) * math.exp(rng.gauss(0.0, 0.01))
        factors.append(level[inst])
        vol.append(rng.uniform(0.5, 2.0))
    scaled = table.with_columns(pl.Series("_f", factors), pl.Series("_v", vol)).with_columns(
        *(pl.col(c) * pl.col("_f") for c in PRICE_COLUMNS),
        pl.col("volume") * pl.col("_v"),
    )
    if "quote_volume" in scaled.columns:
        scaled = scaled.with_columns(pl.col("quote_volume") * pl.col("_f") * pl.col("_v"))
    return scaled.drop("_f", "_v")


def _when(item: object) -> str:
    if isinstance(item, tuple) and item and isinstance(item[0], datetime):
        return f" ({item[0]:%Y-%m-%d %H:%M})"
    if isinstance(item, str):
        found = _TIME.search(item)
        return f" ({found.group(1).replace('T', ' ')})" if found else ""
    return ""


def _first_difference(a: Sequence[object], b: Sequence[object], what: str) -> str:
    for n, (x, y) in enumerate(zip(a, b, strict=False)):
        if x != y:
            return f"{what} nº {n + 1} diferente{_when(x)}"
    return f"{what}: {len(a)} contra {len(b)}" if len(a) != len(b) else ""


def check_no_lookahead(
    run: Callable[[HistoricalBarSource], Trace],
    source: HistoricalBarSource,
    cutoffs: Sequence[datetime],
    seed: int = 7,
) -> list[LeakResult]:
    """Compare the real run with runs whose future was scrambled at each cutoff."""
    table = source.frame()
    real = run(FrameBarSource(source, table))
    results: list[LeakResult] = []
    for n, cutoff in enumerate(cutoffs):
        fake = run(FrameBarSource(source, scramble_after(table, cutoff, seed + n)))
        past_real, past_fake = real.until(cutoff), fake.until(cutoff)
        detail = ""
        for what, a, b in zip(
            ("ordem", "execução", "ponto do patrimônio"), past_real, past_fake, strict=True
        ):
            detail = detail or _first_difference(a, b, what)
        future_changed = [(p.time, round(p.equity, 6)) for p in real.curve] != [
            (p.time, round(p.equity, 6)) for p in fake.curve
        ]
        results.append(LeakResult(cutoff, past_real == past_fake, future_changed, detail))
    return results


def spread_cutoffs(source: HistoricalBarSource, count: int) -> list[datetime]:
    """``count`` cutoffs spread over the period, aligned to bar opens."""
    table = source.frame()
    times = sorted(set(table["open_time"].to_list()))
    if len(times) < count + 2:
        raise ValueError("poucos candles para escolher pontos de corte")
    step = len(times) // (count + 1)
    return [times[step * (i + 1)] for i in range(count)]
