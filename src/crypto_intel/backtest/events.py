"""Event studies (SPEC 10.4): what usually happened after a type of event.

An event is a day whose CLOSE revealed it (e.g. a crash day, or the Fear & Greed index at an
extreme): the study starts at that close, so it only uses what was known then. For each
horizon ``h`` it compares the log return from the event close to ``h`` days later with the
normal ``h``-day return of the same period:

* events closer than ``min_gap`` days to an earlier kept event are dropped, so the event
  returns do not overlap (a crisis that flags 5 days in a row counts once);
* ``t`` of the difference uses the spread of the event returns (``n`` small = little
  evidence; with fewer than ``MIN_EVENTS`` events nothing is concluded);
* the share of events followed by a rise is compared with the normal share;
* volatility after the event: mean absolute daily return over the next ``h`` days divided
  by the mean absolute daily return of the whole period (1 = normal).

Research only (floats); nothing here sends orders or changes a strategy.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

MIN_EVENTS = 10


@dataclass(frozen=True)
class EventHorizon:
    horizon: int
    n: int
    mean: float  # mean log return after the events
    normal: float  # mean log return over every h-day window of the period
    t_stat: float  # t of (mean - normal); nan when n < 2
    up_share: float  # share of events followed by a rise
    normal_up_share: float
    vol_ratio: float  # mean |daily return| in the h days after, / the period's mean

    @property
    def excess(self) -> float:
        return self.mean - self.normal


@dataclass(frozen=True)
class EventStudy:
    first: datetime
    last: datetime
    days: int
    found: int  # event days before removing the overlapping ones
    kept: tuple[datetime, ...]
    horizons: tuple[EventHorizon, ...]


def keep_apart(indices: Sequence[int], min_gap: int) -> list[int]:
    """Keep an event only if it is at least ``min_gap`` days after the last kept one."""
    out: list[int] = []
    for i in sorted(set(indices)):
        if not out or i - out[-1] >= min_gap:
            out.append(i)
    return out


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else math.nan


def _t(xs: Sequence[float], ref: float) -> float:
    n = len(xs)
    if n < 2:
        return math.nan
    m = _mean(xs)
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    return math.nan if var <= 0 else (m - ref) / math.sqrt(var / n)


def study(
    days: Sequence[datetime],
    closes: Sequence[float],
    events: Sequence[int],
    horizons: Sequence[int],
    min_gap: int | None = None,
) -> EventStudy:
    """``events`` are indices into ``days``; ``min_gap`` defaults to the longest horizon."""
    if len(days) != len(closes):
        raise ValueError("séries de tamanhos diferentes")
    if not horizons or min(horizons) < 1:
        raise ValueError("horizontes devem ser dias inteiros a partir de 1")
    if any(i < 0 or i >= len(days) for i in events):
        raise ValueError("evento fora do período")
    n_days = len(closes)
    logc = [math.log(c) for c in closes]
    daily = [abs(logc[i] - logc[i - 1]) for i in range(1, n_days)]
    mean_abs = _mean(daily)
    kept = keep_apart(events, min_gap if min_gap is not None else max(horizons))
    out: list[EventHorizon] = []
    for h in sorted(set(horizons)):
        all_r = [logc[i + h] - logc[i] for i in range(n_days - h)]
        ev = [i for i in kept if i + h < n_days]
        rets = [logc[i + h] - logc[i] for i in ev]
        vols = [_mean(daily[i : i + h]) / mean_abs for i in ev] if mean_abs > 0 else []
        normal = _mean(all_r)
        out.append(
            EventHorizon(
                horizon=h,
                n=len(rets),
                mean=_mean(rets),
                normal=normal,
                t_stat=_t(rets, normal),
                up_share=_mean([1.0 if r > 0 else 0.0 for r in rets]),
                normal_up_share=_mean([1.0 if r > 0 else 0.0 for r in all_r]),
                vol_ratio=_mean(vols),
            )
        )
    return EventStudy(
        first=days[0],
        last=days[-1],
        days=n_days,
        found=len(set(events)),
        kept=tuple(days[i] for i in kept),
        horizons=tuple(out),
    )
