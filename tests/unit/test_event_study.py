"""Event study (F5.05c): returns after events against the normal return of the period."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from crypto_intel.backtest.events import keep_apart, study

DAY0 = datetime(2024, 1, 1, tzinfo=UTC)


def days(n: int) -> list[datetime]:
    return [DAY0 + timedelta(days=i) for i in range(n)]


def test_keep_apart_drops_overlapping_events() -> None:
    assert keep_apart([10, 11, 12, 40, 41, 80, 5], 30) == [5, 40, 80]
    assert keep_apart([], 7) == []


def test_steady_growth_has_no_excess() -> None:
    closes = [100 * math.exp(0.01 * i) for i in range(100)]
    rep = study(days(100), closes, [10, 50], [1, 7])
    h1, h7 = rep.horizons
    assert h1.n == 2 and h1.mean == pytest.approx(0.01) and h1.excess == pytest.approx(0)
    assert h7.mean == pytest.approx(0.07) and h7.up_share == 1.0
    assert math.isnan(h1.t_stat)  # no spread: t is undefined
    assert h1.vol_ratio == pytest.approx(1.0)
    assert rep.kept == (days(100)[10], days(100)[50]) and rep.found == 2


def test_rebound_after_events_shows_up() -> None:
    # flat prices with a wiggle; after each event the price jumps 5% the next day
    closes = [100 * (1 + 0.01 * math.sin(i)) for i in range(300)]
    events = list(range(20, 280, 20))
    for e in events:
        closes[e + 1 :] = [c * 1.05 for c in closes[e + 1 :]]
    rep = study(days(300), closes, events, [1], min_gap=1)
    h = rep.horizons[0]
    assert h.n == len(events)
    assert h.excess > 0.04 and h.t_stat > 10
    assert h.up_share == 1.0 and h.normal_up_share < 0.6
    assert h.vol_ratio > 2


def test_events_too_close_to_the_end_are_left_out() -> None:
    closes = [100.0 + i for i in range(50)]
    rep = study(days(50), closes, [5, 45], [1, 7], min_gap=1)
    assert [h.n for h in rep.horizons] == [2, 1]


def test_bad_input() -> None:
    with pytest.raises(ValueError, match="tamanhos"):
        study(days(5), [1.0] * 4, [], [1])
    with pytest.raises(ValueError, match="horizontes"):
        study(days(5), [1.0] * 5, [], [0])
    with pytest.raises(ValueError, match="fora do período"):
        study(days(5), [1.0] * 5, [5], [1])
