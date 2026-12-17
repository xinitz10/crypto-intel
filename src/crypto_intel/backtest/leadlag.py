"""Lead-lag (SPEC 10.4): does one market's move come before another's?

Both series are aligned on the bars they share (same ``open_time``). For each lag ``k`` the
leader's return of bar ``t - k`` is correlated with the follower's return of bar ``t``. With
``k >= 1`` the leader's bar closed before the follower's bar started, so a real correlation
could be traded; ``k = 0`` is the ordinary same-bar correlation (shown only as reference).
The opposite direction (follower first) is measured too, so a one-way effect is visible.

Two checks against false leaders:

* ``t_own``: t of the leader's coefficient when the follower's OWN return ``k`` bars before
  is also in the regression. Two markets that move together and both give back part of the
  previous move would otherwise look like one leading the other;
* ``rank_corr``: Spearman correlation, less driven by a few extreme bars.

Only consecutive bars count: a pair of returns that crosses a missing bar is dropped.
Research only (floats); nothing here sends orders or changes a strategy.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from crypto_intel.backtest.factors import pearson, spearman, t_of_correlation


@dataclass(frozen=True)
class LagResult:
    lag: int  # > 0: leader first; < 0: follower first; 0: same bar
    n: int
    corr: float
    t_stat: float
    rank_corr: float
    t_own: float  # t of the leader with the follower's own past return in the regression


@dataclass(frozen=True)
class LeadLagReport:
    first: datetime
    last: datetime
    bars: int  # shared bars
    lags: tuple[LagResult, ...]


def _returns(
    times: Sequence[datetime], closes: Sequence[float], step: timedelta
) -> dict[datetime, float]:
    """Log return of each bar against the bar right before it (only consecutive bars)."""
    out: dict[datetime, float] = {}
    for i in range(1, len(times)):
        if times[i] - times[i - 1] == step:
            out[times[i]] = math.log(closes[i] / closes[i - 1])
    return out


def t_controlled(xs: Sequence[float], zs: Sequence[float], ys: Sequence[float]) -> float:
    """t of ``x`` in the least-squares fit ``y = a + b*x + c*z`` (nan when undefined)."""
    n = len(ys)
    if n < 4:
        return math.nan
    mx, mz, my = sum(xs) / n, sum(zs) / n, sum(ys) / n
    x = [v - mx for v in xs]
    z = [v - mz for v in zs]
    y = [v - my for v in ys]
    sxx = sum(a * a for a in x)
    szz = sum(a * a for a in z)
    sxz = sum(a * b for a, b in zip(x, z, strict=True))
    sxy = sum(a * b for a, b in zip(x, y, strict=True))
    szy = sum(a * b for a, b in zip(z, y, strict=True))
    det = sxx * szz - sxz * sxz
    if det <= 0:
        return math.nan
    b = (sxy * szz - szy * sxz) / det
    c = (szy * sxx - sxy * sxz) / det
    rss = sum((yy - b * xx - c * zz) ** 2 for xx, zz, yy in zip(x, z, y, strict=True))
    if rss <= 0:
        return math.nan
    se = math.sqrt(rss / (n - 3) * szz / det)
    return b / se


def lead_lag(
    leader: tuple[Sequence[datetime], Sequence[float]],
    follower: tuple[Sequence[datetime], Sequence[float]],
    max_lag: int,
    step: timedelta,
) -> LeadLagReport:
    if max_lag < 1:
        raise ValueError("a defasagem máxima deve ser pelo menos 1")
    for times, closes in (leader, follower):
        if len(times) != len(closes):
            raise ValueError("séries de tamanhos diferentes")
    lr = _returns(*leader, step)
    fr = _returns(*follower, step)
    shared = sorted(set(leader[0]) & set(follower[0]))
    if not shared:
        raise ValueError("as duas séries não têm barras em comum")
    out: list[LagResult] = []
    for k in range(-max_lag, max_lag + 1):
        first, second = (lr, fr) if k >= 0 else (fr, lr)  # who moves first, who follows
        xs: list[float] = []
        zs: list[float] = []
        ys: list[float] = []
        for t, y in second.items():
            src = t - step * abs(k)
            if src in first:
                xs.append(first[src])
                zs.append(second.get(src, math.nan))
                ys.append(y)
        r = pearson(xs, ys) if len(xs) >= 3 else math.nan
        rho = spearman(xs, ys) if len(xs) >= 3 else math.nan
        own = [(x, z, y) for x, z, y in zip(xs, zs, ys, strict=True) if not math.isnan(z)]
        t_own = (
            math.nan
            if k == 0
            else t_controlled(
                [a for a, _, _ in own], [b for _, b, _ in own], [c for _, _, c in own]
            )
        )
        out.append(LagResult(k, len(xs), r, t_of_correlation(r, len(xs)), rho, t_own))
    return LeadLagReport(shared[0], shared[-1], len(shared), tuple(out))
