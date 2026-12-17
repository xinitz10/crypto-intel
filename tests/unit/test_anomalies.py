"""Anomaly detectors (F5.04c): only the past is used, crashes and peg breaks are flagged."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from crypto_intel.intelligence.anomalies import (
    PEG_CLOSED_OFF,
    PEG_SPIKE,
    Anomaly,
    Level,
    episodes,
    peg_anomalies,
    price_volume_anomalies,
)

DAY0 = datetime(2024, 1, 1, tzinfo=UTC)


def calm(n: int) -> tuple[list[datetime], list[float], list[float]]:
    days = [DAY0 + timedelta(days=i) for i in range(n)]
    closes = [100 * (1 + 0.01 * math.sin(i)) for i in range(n)]
    volumes = [1e6 * (1 + 0.1 * math.cos(i)) for i in range(n)]
    return days, closes, volumes


def test_calm_market_has_no_anomaly() -> None:
    assert price_volume_anomalies(*calm(200)) == []


def test_crash_is_an_alert_and_only_from_that_day() -> None:
    days, closes, volumes = calm(200)
    closes[150:] = [c * 0.8 for c in closes[150:]]  # -20% on day 150, level afterwards
    found = price_volume_anomalies(days, closes, volumes)
    crash = [a for a in found if a.what == "queda fora do normal"]
    assert crash and crash[0].day == days[150]
    assert crash[0].level is Level.ALERT and crash[0].value < -4
    assert all(a.day >= days[150] for a in found)  # nothing flagged before it happened


def test_rally_and_volume_spike() -> None:
    days, closes, volumes = calm(200)
    closes[120:] = [c * 1.25 for c in closes[120:]]
    volumes[160] *= 20
    found = price_volume_anomalies(days, closes, volumes)
    assert any(a.what == "alta fora do normal" and a.day == days[120] for a in found)
    vol = [a for a in found if a.what == "volume fora do normal"]
    assert [a.day for a in vol] == [days[160]] and vol[0].level is Level.ALERT


def test_low_volume_is_not_an_anomaly() -> None:
    days, closes, volumes = calm(200)
    volumes[160] /= 20
    assert price_volume_anomalies(days, closes, volumes) == []


def test_the_first_window_is_not_judged() -> None:
    days, closes, volumes = calm(80)
    closes[50:] = [c * 0.5 for c in closes[50:]]
    assert price_volume_anomalies(days, closes, volumes) == []  # fewer than 90 past days


def test_peg_levels() -> None:
    days = [DAY0 + timedelta(days=i) for i in range(5)]
    lows = [0.9995, 0.993, 0.97, 0.999, 0.20]
    highs = [1.0005, 1.001, 1.0, 1.021, 1.0]
    closes = [1.0, 0.994, 0.98, 1.012, 0.999]
    found = peg_anomalies(days, lows, highs, closes)
    assert [(a.day, a.level, a.what) for a in found] == [
        (days[1], Level.WATCH, PEG_CLOSED_OFF),
        (days[2], Level.ALERT, PEG_CLOSED_OFF),
        (days[3], Level.WATCH, PEG_CLOSED_OFF),  # high 1.021, but it closed 1.2% away
        (days[4], Level.WATCH, PEG_SPIKE),  # one stray trade at 0.20, closed at 0.999
    ]
    assert found[1].value == pytest.approx(0.02)  # the close decides: 0.98
    assert found[3].value == pytest.approx(0.80)


def test_mismatched_lengths() -> None:
    days, closes, volumes = calm(10)
    with pytest.raises(ValueError, match="tamanhos"):
        price_volume_anomalies(days, closes[:-1], volumes)
    with pytest.raises(ValueError, match="tamanhos"):
        peg_anomalies(days, [1.0] * 10, [1.0] * 10, [1.0] * 9)


def test_episodes_join_days_close_together() -> None:
    def a(d: int) -> Anomaly:
        return Anomaly(DAY0 + timedelta(days=d), Level.WATCH, "x", 3.5)

    eps = episodes([a(10), a(1), a(3), a(6), a(20)])
    assert [[x.day.day for x in e] for e in eps] == [[2, 4, 7], [11], [21]]
    assert episodes([]) == []
