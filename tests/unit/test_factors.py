"""Factor analysis: point-in-time reading, correlations, quintiles, honest t statistic."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from crypto_intel.backtest.factors import (
    Point,
    analyze,
    as_of,
    pearson,
    quantile_means,
    ranks,
    spearman,
    t_of_correlation,
)

T0 = datetime(2024, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def test_ranks_share_ties() -> None:
    assert ranks([10.0, 20.0, 20.0, 5.0]) == [2.0, 3.5, 3.5, 1.0]


def test_correlations() -> None:
    xs = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert pearson(xs, [2 * x for x in xs]) == pytest.approx(1.0)
    assert pearson(xs, [-x for x in xs]) == pytest.approx(-1.0)
    assert spearman(xs, [x**3 for x in xs]) == pytest.approx(1.0)  # monotone, not linear
    assert pearson(xs, xs) == pytest.approx(1.0)
    assert math.isnan(pearson(xs, [1.0] * 5))  # constant: undefined, not zero
    assert math.isnan(pearson([1.0], [1.0]))
    assert t_of_correlation(0.5, 27) == pytest.approx(0.5 * math.sqrt(25 / 0.75))
    assert math.isnan(t_of_correlation(1.0, 10))
    assert math.isnan(t_of_correlation(0.1, 2))


def test_as_of_uses_only_what_was_published_and_drops_stale_values() -> None:
    # day 0 published on day 1; day 2 published on day 3
    pts = [Point(T0 + DAY, 1.0, T0), Point(T0 + 3 * DAY, 2.0, T0 + 2 * DAY)]
    at = [T0, T0 + DAY, T0 + 2 * DAY, T0 + 3 * DAY, T0 + 5 * DAY, T0 + 6 * DAY]
    assert as_of(pts, at, timedelta(days=3)) == [None, 1.0, 1.0, 2.0, 2.0, None]


def test_age_counts_from_the_measured_day_not_from_publication() -> None:
    late = [Point(T0 + 3 * DAY, 1.0, T0)]  # day 0 published only on day 3
    assert as_of(late, [T0 + 3 * DAY, T0 + 4 * DAY], timedelta(days=3)) == [1.0, None]


def test_a_late_revision_of_an_old_day_does_not_hide_the_newest_day() -> None:
    pts = [Point(T0 + 2 * DAY, 2.0, T0 + DAY), Point(T0 + 3 * DAY, 9.0, T0)]
    assert as_of(pts, [T0 + 3 * DAY], timedelta(days=3)) == [2.0]


def test_quantile_means() -> None:
    xs = [float(i) for i in range(10)]
    ys = [float(i) for i in range(10)]
    assert quantile_means(xs, ys, 5) == (0.5, 2.5, 4.5, 6.5, 8.5)


def _prices(rets: list[float]) -> list[float]:
    out = [100.0]
    for r in rets:
        out.append(out[-1] * math.exp(r))
    return out


def test_a_factor_that_knows_tomorrow_has_ic_one() -> None:
    rng = random.Random(1)  # noqa: S311 - reproducible test data
    rets = [rng.gauss(0, 0.02) for _ in range(300)]
    closes = _prices(rets)
    times = [T0 + i * DAY for i in range(len(closes))]
    factor: list[float | None] = [*rets, None]  # factor[t] = return from t to t+1
    rep = analyze(times, closes, factor, [1, 7])
    one = rep.horizons[0]
    assert one.ic == pytest.approx(1.0) and one.rank_ic == pytest.approx(1.0)
    assert one.spread > 0 and list(one.quantile_means) == sorted(one.quantile_means)
    seven = rep.horizons[1]
    assert seven.n_independent == math.ceil(seven.n / 7)  # only non-overlapping days
    assert 0 < seven.rank_ic < 1
    assert seven.t_min <= seven.t_stat <= seven.t_max  # first-day choice shown as a range
    assert one.t_min == one.t_max == one.t_stat or math.isnan(one.t_stat)


def test_noise_has_small_ic_and_high_turnover() -> None:
    rng = random.Random(2)  # noqa: S311 - reproducible test data
    closes = _prices([rng.gauss(0, 0.02) for _ in range(400)])
    times = [T0 + i * DAY for i in range(len(closes))]
    factor: list[float | None] = [rng.random() for _ in closes]
    rep = analyze(times, closes, factor, [1])
    assert abs(rep.horizons[0].rank_ic) < 0.15
    assert abs(rep.horizons[0].t_stat) < 3
    assert rep.turnover > 0.7


def test_slow_factor_has_low_turnover_and_missing_days_are_skipped() -> None:
    closes = _prices([0.001] * 200)
    times = [T0 + i * DAY for i in range(len(closes))]
    factor: list[float | None] = [None if i % 10 == 0 else float(i) for i in range(len(closes))]
    rep = analyze(times, closes, factor, [1])
    assert rep.days == len([f for f in factor if f is not None])
    assert rep.turnover < 0.05


def test_too_little_data_is_an_error() -> None:
    closes = _prices([0.0] * 20)
    times = [T0 + i * DAY for i in range(len(closes))]
    with pytest.raises(ValueError, match="poucos dias"):
        analyze(times, closes, [1.0] * len(closes), [1])
    closes = _prices([0.0] * 40)
    times = [T0 + i * DAY for i in range(len(closes))]
    with pytest.raises(ValueError, match="curto demais"):
        analyze(times, closes, [float(i) for i in range(len(closes))], [30])
    with pytest.raises(ValueError, match="tamanhos"):
        analyze(times, closes, [1.0], [1])
