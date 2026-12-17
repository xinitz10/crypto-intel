"""Scores per dimension (F3.02): each feature becomes a past-only percentile, -100..+100.

For every feature value at bar t we ask "where does this value sit among the values
the same asset had *before* t?" (a percentile over a rolling window of past rows).
Only rows strictly earlier than t are in the reference set, so a score never looks
at the future and never even at itself. The percentile p (0..1) becomes a score
``200 * p - 100``: -100 = lowest ever seen in the window, 0 = typical, +100 = highest.

A dimension score is the average of its features' scores (each feature can be
flipped with a sign so that "+" always means the same thing inside a dimension).

Confidence (0..1) is a *heuristic*, labelled as such: it multiplies
* coverage: share of the dimension's features that exist at t;
* depth: how much past the percentiles are based on (full at ``window`` rows);
* agreement: 1 - average distance of the features from the dimension score / 100,
  so features pointing in opposite directions lower it. A dimension with a single
  feature has nothing to agree with, so its agreement is fixed at ``SINGLE_AGREEMENT``
  (at most "média").

Dimensions available with spot candles only (derivatives come later):
* ``trend``: + = strong uptrend relative to the asset's own history;
* ``volatility``: + = volatility high relative to its own history;
* ``buy_pressure``: + = more volume bought at market than usual.

Dimensions from data outside the price (F5.02; empty when the data was not downloaded or
does not exist for the asset; see ``reporting/external_features.py``):
* ``sentiment``: + = more greed than usual (Fear & Greed index, the whole market);
* ``liquidity``: + = more new money in dollar stablecoins than usual (30 days);
* ``valuation``: + = price high against what holders paid (MVRV; BTC and ETH);
* ``exchange_flows``: + = more coins going INTO exchanges than usual (often to be sold).
"""

from __future__ import annotations

import bisect
import math
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

import polars as pl

from crypto_intel.features.engine import FeatureRow

# dimension -> ((feature, sign), ...): sign +1 keeps, -1 flips the feature's direction
DIMENSIONS: dict[str, tuple[tuple[str, int], ...]] = {
    "trend": (
        ("ret_7d", 1),
        ("ret_30d", 1),
        ("ret_90d", 1),
        ("sma50_gap", 1),
        ("sma200_gap", 1),
        ("sma50_slope", 1),
        ("donchian20", 1),
    ),
    "volatility": (
        ("vol_cc30", 1),
        ("vol_park30", 1),
        ("vol_gk30", 1),
        ("atr14_pct", 1),
        ("bb_width20", 1),
    ),
    "buy_pressure": (("taker_buy7", 1),),
    "sentiment": (("fear_greed", 1),),
    "liquidity": (("stablecoins_30d", 1),),
    "valuation": (("mvrv", 1),),
    "exchange_flows": (("exchange_netflow_30d", 1),),
}

SINGLE_AGREEMENT = 0.5

SCORED_FEATURES: tuple[str, ...] = tuple(
    dict.fromkeys(f for feats in DIMENSIONS.values() for f, _ in feats)
)


@dataclass(frozen=True)
class ScoreParams:
    window: int = 1460  # past rows in the reference set (1460 daily bars = 4 years)
    min_history: int = 365  # fewer past values than this: no score


@dataclass(frozen=True)
class DimensionScore:
    score: float  # -100..+100
    confidence: float  # 0..1, heuristic
    contributors: tuple[tuple[str, float], ...]  # (feature, signed score), strongest first
    history: int = 0  # past values behind the scores (the shortest among the features)
    coverage: float = 1.0  # share of the dimension's features available
    agreement: float = 1.0  # 1 = all features say the same thing

    @property
    def confidence_label(self) -> str:
        return confidence_label(self.confidence)


@dataclass(frozen=True)
class ScoreRow:
    instrument: str
    open_time: datetime
    available_time: datetime
    features: dict[str, float | None]  # per-feature score, -100..+100 (sign not applied)
    dimensions: dict[str, DimensionScore | None]


def confidence_label(c: float) -> str:
    return "alta" if c >= 0.7 else "média" if c >= 0.4 else "baixa"


def percentile_score(x: float, past_sorted: list[float]) -> float:
    """Score -100..+100 of ``x`` against already-sorted past values (ties count half)."""
    below = bisect.bisect_left(past_sorted, x)
    equal = bisect.bisect_right(past_sorted, x) - below
    p = (below + 0.5 * equal) / len(past_sorted)
    return 200.0 * p - 100.0


@dataclass
class _History:
    window: int
    order: deque[float] = field(default_factory=deque[float])
    ranked: list[float] = field(default_factory=list[float])

    def add(self, x: float) -> None:
        self.order.append(x)
        bisect.insort(self.ranked, x)
        if len(self.order) > self.window:
            old = self.order.popleft()
            del self.ranked[bisect.bisect_left(self.ranked, old)]


def _dimension(
    feats: tuple[tuple[str, int], ...],
    scores: dict[str, float | None],
    depth: dict[str, int],
    params: ScoreParams,
) -> DimensionScore | None:
    signed = [(f, s * v) for f, s in feats if (v := scores[f]) is not None]
    if not signed:
        return None
    score = sum(v for _, v in signed) / len(signed)
    coverage = len(signed) / len(feats)
    hist = min(depth[f] for f, _ in signed)
    depth_factor = min(1.0, hist / params.window)
    spread = sum(abs(v - score) for _, v in signed) / len(signed)
    agreement = max(0.0, 1.0 - spread / 100.0) if len(feats) > 1 else SINGLE_AGREEMENT
    contributors = tuple(sorted(signed, key=lambda fv: (-abs(fv[1]), fv[0])))
    return DimensionScore(
        score, coverage * depth_factor * agreement, contributors, hist, coverage, agreement
    )


class ScoreEngine:
    """Feed ``FeatureRow`` in time order (any number of instruments); get one score row each."""

    def __init__(self, params: ScoreParams | None = None) -> None:
        self.params = params or ScoreParams()
        self._hist: dict[str, dict[str, _History]] = {}

    def on_row(self, row: FeatureRow) -> ScoreRow:
        hist = self._hist.setdefault(
            row.instrument, {f: _History(self.params.window) for f in SCORED_FEATURES}
        )
        scores: dict[str, float | None] = {}
        depth: dict[str, int] = {}
        for f in SCORED_FEATURES:
            h = hist[f]
            x = row.values.get(f)
            ok = x is not None and math.isfinite(x)
            scores[f] = (
                percentile_score(x, h.ranked)
                if ok and x is not None and len(h.ranked) >= self.params.min_history
                else None
            )
            depth[f] = len(h.ranked)
            if ok and x is not None:
                h.add(x)  # only after scoring: the reference set is strictly the past
        dims = {
            name: _dimension(feats, scores, depth, self.params)
            for name, feats in DIMENSIONS.items()
        }
        return ScoreRow(row.instrument, row.open_time, row.available_time, scores, dims)


def score_rows(rows: Iterable[FeatureRow], params: ScoreParams | None = None) -> list[ScoreRow]:
    engine = ScoreEngine(params)
    return [engine.on_row(r) for r in rows]


def scores_frame(rows: Iterable[ScoreRow]) -> pl.DataFrame:
    """Flat table: one line per bar with every dimension's score and confidence."""
    records: list[dict[str, object]] = []
    for r in rows:
        rec: dict[str, object] = {
            "instrument": r.instrument,
            "open_time": r.open_time,
            "available_time": r.available_time,
        }
        for name, d in r.dimensions.items():
            rec[f"{name}_score"] = None if d is None else d.score
            rec[f"{name}_confidence"] = None if d is None else d.confidence
        records.append(rec)
    schema: dict[str, pl.DataType | type[pl.DataType]] = {
        "instrument": pl.String,
        "open_time": pl.Datetime("us", "UTC"),
        "available_time": pl.Datetime("us", "UTC"),
    }
    for name in DIMENSIONS:
        schema[f"{name}_score"] = pl.Float64
        schema[f"{name}_confidence"] = pl.Float64
    return pl.DataFrame(records, schema=schema)
