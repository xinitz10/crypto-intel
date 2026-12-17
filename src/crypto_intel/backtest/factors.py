"""Factor analysis (SPEC 10.4): how well a daily value anticipates future returns.

For each daily candle the factor is read **as of the candle close** (only points whose
``available_time`` is not after it, and whose measured day is not older than ``max_age``);
the future return is
``ln(close[t+h] / close[t])``. For each horizon ``h`` the report gives:

* IC (Pearson correlation) and rank IC (Spearman) between factor and future return;
* a t statistic of the rank IC measured on **non-overlapping** points only (every h-th day),
  because overlapping returns make the usual t far too optimistic; as the result depends on
  which day the sampling starts, the range of t over all h possible starts is shown too;
* the mean future return in each quintile of the factor and the top-minus-bottom spread;
* the factor's turnover: 1 - autocorrelation of its ranks from one day to the next.

Research only (floats); nothing here sends orders or changes a strategy.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

MAX_AGE = timedelta(days=3)
QUANTILES = 5
MIN_POINTS = 30


@dataclass(frozen=True)
class Point:
    available: datetime
    value: float
    event: datetime  # the day the value measures (its age counts from here)


@dataclass(frozen=True)
class HorizonResult:
    horizon: int
    n: int
    ic: float
    rank_ic: float
    n_independent: int
    t_stat: float
    t_min: float  # range of t over every possible first day of the non-overlapping sample
    t_max: float
    quantile_means: tuple[float, ...]  # mean future log return, lowest quintile first

    @property
    def spread(self) -> float:
        return self.quantile_means[-1] - self.quantile_means[0]


@dataclass(frozen=True)
class FactorReport:
    first: datetime
    last: datetime
    days: int
    turnover: float
    horizons: tuple[HorizonResult, ...]


def as_of(
    points: Sequence[Point], at: Sequence[datetime], max_age: timedelta
) -> list[float | None]:
    """Value of the most recent measured day already published at each moment of ``at``;
    None when nothing was published yet or that day is older than ``max_age``."""
    pts = sorted(points, key=lambda p: p.available)
    times = [p.available for p in pts]
    newest: list[Point] = []  # newest measured day among the first k+1 published points
    for p in pts:
        newest.append(p if not newest or p.event >= newest[-1].event else newest[-1])
    out: list[float | None] = []
    for t in at:
        k = bisect_right(times, t)
        if k == 0 or t - newest[k - 1].event > max_age:
            out.append(None)
        else:
            out.append(newest[k - 1].value)
    return out


def ranks(xs: Sequence[float]) -> list[float]:
    """Average ranks (ties share the mean rank), starting at 1."""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        mean_rank = (i + j) / 2 + 1
        for k in range(i, j + 1):
            out[order[k]] = mean_rank
        i = j + 1
    return out


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = len(xs)
    if n < 2 or n != len(ys):
        return math.nan
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return math.nan
    return sxy / math.sqrt(sxx * syy)


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float:
    return pearson(ranks(xs), ranks(ys))


def t_of_correlation(r: float, n: int) -> float:
    if n < 3 or math.isnan(r) or abs(r) >= 1:
        return math.nan
    return r * math.sqrt((n - 2) / (1 - r * r))


def quantile_means(
    xs: Sequence[float], ys: Sequence[float], q: int = QUANTILES
) -> tuple[float, ...]:
    """Mean of ``ys`` in each of ``q`` equal-count groups of ``xs`` (by rank)."""
    order = sorted(range(len(xs)), key=lambda i: (xs[i], i))
    n = len(order)
    out: list[float] = []
    for g in range(q):
        idx = order[g * n // q : (g + 1) * n // q]
        out.append(sum(ys[i] for i in idx) / len(idx) if idx else math.nan)
    return tuple(out)


def analyze(
    times: Sequence[datetime],
    closes: Sequence[float],
    factor: Sequence[float | None],
    horizons: Sequence[int],
) -> FactorReport:
    """Factor (already as of each close) against future log returns of ``closes``."""
    if not (len(times) == len(closes) == len(factor)):
        raise ValueError("séries de tamanhos diferentes")
    known = [i for i, f in enumerate(factor) if f is not None]
    fv = [math.nan if f is None else f for f in factor]
    if len(known) < MIN_POINTS:
        raise ValueError(f"poucos dias com o fator ({len(known)}; mínimo {MIN_POINTS})")
    results: list[HorizonResult] = []
    for h in horizons:
        idx = [i for i in known if i + h < len(closes)]
        if len(idx) < MIN_POINTS:
            raise ValueError(f"período curto demais para o horizonte de {h} dias")
        xs = [fv[i] for i in idx]
        ys = [math.log(closes[i + h] / closes[i]) for i in idx]
        ts = [_sparse_t(idx[o::h], fv, closes, h) for o in range(h)]
        valid = [t for t in ts if not math.isnan(t)]
        sparse = idx[::h]
        results.append(
            HorizonResult(
                horizon=h,
                n=len(idx),
                ic=pearson(xs, ys),
                rank_ic=spearman(xs, ys),
                n_independent=len(sparse),
                t_stat=ts[0],
                t_min=min(valid) if valid else math.nan,
                t_max=max(valid) if valid else math.nan,
                quantile_means=quantile_means(xs, ys),
            )
        )
    values = [fv[i] for i in known]
    pairs = [
        (known[k], known[k + 1]) for k in range(len(known) - 1) if known[k + 1] == known[k] + 1
    ]
    rk = ranks(values)
    pos = {i: k for k, i in enumerate(known)}
    auto = pearson([rk[pos[a]] for a, _ in pairs], [rk[pos[b]] for _, b in pairs])
    return FactorReport(
        first=times[known[0]],
        last=times[known[-1]],
        days=len(known),
        turnover=1 - auto if not math.isnan(auto) else math.nan,
        horizons=tuple(results),
    )


def _sparse_t(sample: Sequence[int], fv: Sequence[float], closes: Sequence[float], h: int) -> float:
    xs = [fv[i] for i in sample]
    ys = [math.log(closes[i + h] / closes[i]) for i in sample]
    return t_of_correlation(spearman(xs, ys), len(sample))
