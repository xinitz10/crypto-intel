"""Scores per dimension (F3.02): normalisation uses only the past."""

import random
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from crypto_intel.features.engine import FEATURES, FeatureRow
from crypto_intel.intelligence.scores import (
    DIMENSIONS,
    SCORED_FEATURES,
    ScoreParams,
    confidence_label,
    percentile_score,
    score_rows,
    scores_frame,
)

T0 = datetime(2020, 1, 1, tzinfo=UTC)
SMALL = ScoreParams(window=50, min_history=20)


def rows(
    series: Mapping[str, Sequence[float | None]], instrument: str = "binance:BTCUSDT"
) -> list[FeatureRow]:
    n = len(next(iter(series.values())))
    out: list[FeatureRow] = []
    for i in range(n):
        values: dict[str, float | None] = dict.fromkeys(FEATURES)
        for name, xs in series.items():
            values[name] = xs[i]
        t = T0 + timedelta(days=i)
        out.append(FeatureRow(instrument, t, t + timedelta(days=1), values))
    return out


def random_series(seed: int, n: int = 300) -> dict[str, list[float | None]]:
    rng = random.Random(seed)  # noqa: S311 - test data, not security
    return {f: [rng.gauss(0, 1) for _ in range(n)] for f in SCORED_FEATURES}


def brute(xs: list[float], i: int, params: ScoreParams) -> float | None:
    past = xs[max(0, i - params.window) : i]
    if len(past) < params.min_history:
        return None
    below = sum(1 for p in past if p < xs[i])
    equal = sum(1 for p in past if p == xs[i])
    return 200.0 * (below + 0.5 * equal) / len(past) - 100.0


def test_percentile_matches_brute_force_over_rolling_past() -> None:
    series = random_series(1)
    # some ties, to exercise the "ties count half" rule
    series["ret_7d"] = [float(round(x or 0.0)) for x in series["ret_7d"]]
    out = score_rows(rows(series), SMALL)
    for f in SCORED_FEATURES:
        xs = [x for x in series[f] if x is not None]
        for i, r in enumerate(out):
            got, want = r.features[f], brute(xs, i, SMALL)
            assert (got is None and want is None) or got == pytest.approx(want), (f, i)


def test_future_values_never_change_past_scores() -> None:
    series = random_series(2)
    full = score_rows(rows(series), SMALL)
    changed = {f: xs[:200] + [x * 50 if x else 0.0 for x in xs[200:]] for f, xs in series.items()}
    other = score_rows(rows(changed), SMALL)
    assert other[:200] == full[:200]
    assert other[200:] != full[200:]
    prefix = score_rows(rows({f: xs[:120] for f, xs in series.items()}), SMALL)
    assert prefix == full[:120]


def test_value_is_not_compared_with_itself() -> None:
    xs: list[float | None] = [float(i) for i in range(30)]  # each value is a new high
    out = score_rows(rows({"ret_7d": xs}), SMALL)
    assert all(r.features["ret_7d"] is None for r in out[:20])
    assert all(r.features["ret_7d"] == 100.0 for r in out[20:])  # above every past value
    low = score_rows(rows({"ret_7d": [float(-i) for i in range(30)]}), SMALL)
    assert all(r.features["ret_7d"] == -100.0 for r in low[20:])


def test_scores_stay_in_range_and_dimensions_average_their_features() -> None:
    out = score_rows(rows(random_series(3)), SMALL)
    for r in out[SMALL.min_history :]:
        for name, feats in DIMENSIONS.items():
            d = r.dimensions[name]
            assert d is not None
            assert -100.0 <= d.score <= 100.0
            assert 0.0 <= d.confidence <= 1.0
            vals = [s * (r.features[f] or 0.0) for f, s in feats]
            assert d.score == pytest.approx(sum(vals) / len(vals))
            mags = [abs(v) for _, v in d.contributors]
            assert mags == sorted(mags, reverse=True)


def test_confidence_rewards_agreement_coverage_and_depth() -> None:
    n = 200
    base = [float(i % 37) for i in range(n)]
    trend = [f for f, _ in DIMENSIONS["trend"]]
    agree = {f: list(base) for f in trend}
    split = {f: (list(base) if k % 2 else [-x for x in base]) for k, f in enumerate(trend)}
    partial: dict[str, list[float | None]] = {f: list(base) for f in trend}
    for f in trend[:3]:
        partial[f] = [None] * n
    last = {
        k: score_rows(rows(v), SMALL)[-1].dimensions["trend"]
        for k, v in (("agree", agree), ("split", split), ("partial", partial))
    }
    a, s, p = last["agree"], last["split"], last["partial"]
    assert a is not None and s is not None and p is not None
    assert a.confidence > s.confidence
    assert p.confidence == pytest.approx(a.confidence * 4 / 7)
    young = score_rows(rows(agree), SMALL)[SMALL.min_history].dimensions["trend"]
    assert young is not None and young.confidence < a.confidence


def test_single_feature_dimension_is_never_highly_confident() -> None:
    out = score_rows(rows(random_series(6, 400)), ScoreParams(window=50, min_history=20))
    confs = [d.confidence for r in out if (d := r.dimensions["buy_pressure"]) is not None]
    assert confs and max(confs) == pytest.approx(0.5)
    assert {confidence_label(c) for c in confs} <= {"média", "baixa"}


def test_instruments_are_scored_separately_and_bad_values_skipped() -> None:
    series = random_series(4, 100)
    eth = {f: [x * 1000 if x else 0.0 for x in xs] for f, xs in series.items()}
    merged = sorted(
        rows(series) + rows(eth, "binance:ETHUSDT"), key=lambda r: (r.open_time, r.instrument)
    )
    out = score_rows(merged, SMALL)
    btc = [r for r in out if r.instrument == "binance:BTCUSDT"]
    assert btc == score_rows(rows(series), SMALL)
    # scaling every value of an asset does not change its percentiles
    eth_out = [r.features for r in out if r.instrument == "binance:ETHUSDT"]
    assert eth_out == [r.features for r in btc]
    nan = {"ret_7d": [*[float(i) for i in range(25)], float("nan"), 30.0]}
    got = score_rows(rows(nan), SMALL)
    assert got[25].features["ret_7d"] is None
    assert got[26].features["ret_7d"] == 100.0


def test_percentile_score_edges() -> None:
    past = [1.0, 2.0, 3.0, 4.0]
    assert percentile_score(0.0, past) == -100.0
    assert percentile_score(9.0, past) == 100.0
    assert percentile_score(2.5, past) == 0.0
    assert percentile_score(2.0, past) == pytest.approx(-25.0)  # 1 below + half a tie


def test_frame_and_labels() -> None:
    out = score_rows(rows(random_series(5, 60)), SMALL)
    frame = scores_frame(out)
    assert frame.height == 60
    assert frame["trend_score"][: SMALL.min_history].null_count() == SMALL.min_history
    assert [confidence_label(c) for c in (0.9, 0.5, 0.1)] == ["alta", "média", "baixa"]
