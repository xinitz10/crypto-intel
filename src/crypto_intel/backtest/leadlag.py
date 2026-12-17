"""Lead-lag (SPEC 10.4): does one market's move come before another's?

Both series are aligned on the bars they share (same ``open_time``). For each lag ``k`` the
leader's return of bar ``t - k`` is correlated with the follower's return of bar ``t``. With
``k >= 1`` the leader's bar closed before the follower's bar started, so a real correlation
could be traded; ``k = 0`` is the ordinary same-bar correlation (shown only as reference).
The opposite direction (follower first) is measured too, so a one-way effect is visible.

Only consecutive bars count: a pair of returns that crosses a missing bar is dropped.
Research only (floats); nothing here sends orders or changes a strategy.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from crypto_intel.backtest.factors import pearson, t_of_correlation


@dataclass(frozen=True)
class LagResult:
    lag: int  # > 0: leader first; < 0: follower first; 0: same bar
    n: int
    corr: float
    t_stat: float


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
        xs: list[float] = []
        ys: list[float] = []
        for t in fr if k >= 0 else lr:
            src = t - step * abs(k)
            if k >= 0 and src in lr:
                xs.append(lr[src])
                ys.append(fr[t])
            elif k < 0 and src in fr:
                xs.append(fr[src])
                ys.append(lr[t])
        r = pearson(xs, ys) if len(xs) >= 3 else math.nan
        out.append(LagResult(k, len(xs), r, t_of_correlation(r, len(xs))))
    return LeadLagReport(shared[0], shared[-1], len(shared), tuple(out))
