"""Market regimes v1 (F3.04): interpretable rules on top of the dimension scores.

Each day gets a *raw* regime from that day's scores alone, then a *confirmed* regime
that only changes after the raw one has repeated for ``confirm_days`` days in a row
(so a single noisy day does not flip the label). Both use only data up to that day.

Rules (thresholds are heuristic, labelled as such; first match wins):

1. ``capitulation``: trend <= -50, volatility >= 60 and the 7-day return score <= -80
   (a violent fall on top of a downtrend);
2. ``euphoria``: trend >= 60, volatility >= 30 and the 30-day return and distance
   from the 200-day average both scored >= 80 (a stretched, fast rally);
3. ``bull_calm`` / ``bull_volatile``: trend >= ``trend_band``, split by volatility
   at ``vol_high``;
4. ``bear``: trend <= -``trend_band``;
5. ``range``: anything in between.

Without trend or volatility scores the regime is ``None`` (not enough history).
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from crypto_intel.intelligence.scores import ScoreRow

REGIMES: tuple[str, ...] = (
    "bull_calm",
    "bull_volatile",
    "range",
    "bear",
    "capitulation",
    "euphoria",
)


@dataclass(frozen=True)
class RegimeParams:
    trend_band: float = 25.0
    vol_high: float = 30.0
    confirm_days: int = 3


@dataclass(frozen=True)
class RegimeRow:
    instrument: str
    open_time: datetime
    available_time: datetime
    raw: str | None
    regime: str | None  # confirmed
    days_in_regime: int  # consecutive days with this confirmed regime, today included


def classify(row: ScoreRow, params: RegimeParams) -> str | None:
    t, v = row.dimensions.get("trend"), row.dimensions.get("volatility")
    if t is None or v is None:
        return None
    f = row.features
    r7, r30, gap200 = f.get("ret_7d"), f.get("ret_30d"), f.get("sma200_gap")
    if t.score <= -50 and v.score >= 60 and r7 is not None and r7 <= -80:
        return "capitulation"
    if (
        t.score >= 60
        and v.score >= params.vol_high
        and r30 is not None
        and r30 >= 80
        and gap200 is not None
        and gap200 >= 80
    ):
        return "euphoria"
    if t.score >= params.trend_band:
        return "bull_volatile" if v.score >= params.vol_high else "bull_calm"
    if t.score <= -params.trend_band:
        return "bear"
    return "range"


@dataclass
class _State:
    regime: str | None = None
    days: int = 0
    candidate: str | None = None
    streak: int = 0


class RegimeTracker:
    """Feed score rows in time order (any number of instruments)."""

    def __init__(self, params: RegimeParams | None = None) -> None:
        self.params = params or RegimeParams()
        self._state: dict[str, _State] = {}

    def on_row(self, row: ScoreRow) -> RegimeRow:
        s = self._state.setdefault(row.instrument, _State())
        raw = classify(row, self.params)
        if raw == s.candidate:
            s.streak += 1
        else:
            s.candidate, s.streak = raw, 1
        if raw is None:
            s.regime, s.days = None, 0
        elif s.regime is None or (raw != s.regime and s.streak >= self.params.confirm_days):
            # the first regime is taken at once; later changes need confirmation
            s.regime, s.days = raw, 1
        else:
            s.days += 1
        return RegimeRow(row.instrument, row.open_time, row.available_time, raw, s.regime, s.days)


def regime_rows(rows: Iterable[ScoreRow], params: RegimeParams | None = None) -> list[RegimeRow]:
    tracker = RegimeTracker(params)
    return [tracker.on_row(r) for r in rows]


def transition_matrix(seq: Sequence[str | None]) -> dict[str, dict[str, float]]:
    """P(regime tomorrow | regime today), from consecutive labelled days."""
    counts: dict[str, dict[str, int]] = {a: dict.fromkeys(REGIMES, 0) for a in REGIMES}
    for a, b in itertools.pairwise(seq):
        if a is not None and b is not None:
            counts[a][b] += 1
    out: dict[str, dict[str, float]] = {}
    for a, row in counts.items():
        total = sum(row.values())
        out[a] = {b: (n / total if total else 0.0) for b, n in row.items()}
    return out


def spells(seq: Sequence[str | None]) -> list[tuple[str, int, int]]:
    """Runs of the same regime: (regime, first index, length)."""
    out: list[tuple[str, int, int]] = []
    i = 0
    while i < len(seq):
        j = i
        while j + 1 < len(seq) and seq[j + 1] == seq[i]:
            j += 1
        label = seq[i]
        if label is not None:
            out.append((label, i, j - i + 1))
        i = j + 1
    return out
