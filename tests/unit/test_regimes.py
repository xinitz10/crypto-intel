"""Market regimes v1 (F3.04): rules, confirmation and transition matrix."""

from datetime import UTC, datetime, timedelta

import pytest

from crypto_intel.intelligence.regimes import (
    REGIMES,
    RegimeParams,
    classify,
    regime_rows,
    spells,
    transition_matrix,
)
from crypto_intel.intelligence.scores import DimensionScore, ScoreRow

T0 = datetime(2020, 1, 1, tzinfo=UTC)
P = RegimeParams()


def row(
    trend: float | None,
    vol: float | None,
    i: int = 0,
    r7: float = 0.0,
    r30: float = 0.0,
    gap200: float = 0.0,
    inst: str = "binance:BTCUSDT",
) -> ScoreRow:
    def dim(x: float | None) -> DimensionScore | None:
        return None if x is None else DimensionScore(x, 1.0, ())

    t = T0 + timedelta(days=i)
    return ScoreRow(
        inst,
        t,
        t + timedelta(days=1),
        {"ret_7d": r7, "ret_30d": r30, "sma200_gap": gap200},
        {"trend": dim(trend), "volatility": dim(vol), "buy_pressure": None},
    )


@pytest.mark.parametrize(
    ("args", "kw", "want"),
    [
        ((None, 10.0), {}, None),
        ((50.0, None), {}, None),
        ((50.0, 10.0), {}, "bull_calm"),
        ((50.0, 30.0), {}, "bull_volatile"),
        ((24.9, 90.0), {}, "range"),
        ((-24.9, 0.0), {}, "range"),
        ((-25.0, 0.0), {}, "bear"),
        ((-60.0, 70.0), {"r7": -85.0}, "capitulation"),
        ((-60.0, 70.0), {"r7": -70.0}, "bear"),
        ((70.0, 40.0), {"r30": 85.0, "gap200": 90.0}, "euphoria"),
        ((70.0, 40.0), {"r30": 85.0, "gap200": 70.0}, "bull_volatile"),
        ((70.0, 10.0), {"r30": 85.0, "gap200": 90.0}, "bull_calm"),
    ],
)
def test_rules(args: tuple[float | None, float | None], kw: dict[str, float], want: str) -> None:
    r7, r30, gap = (kw.get(k, 0.0) for k in ("r7", "r30", "gap200"))
    assert classify(row(args[0], args[1], r7=r7, r30=r30, gap200=gap), P) == want


def test_change_needs_confirmation() -> None:
    trends = [50.0] * 3 + [-50.0] * 2 + [50.0] + [-50.0] * 3 + [0.0] * 2
    out = regime_rows([row(t, 0.0, i) for i, t in enumerate(trends)], P)
    assert [r.raw for r in out] == [
        *["bull_calm"] * 3,
        "bear",
        "bear",
        "bull_calm",
        *["bear"] * 3,
        "range",
        "range",
    ]
    # two bear days are not enough; the third consecutive one switches
    assert [r.regime for r in out] == [*["bull_calm"] * 8, "bear", "bear", "bear"]
    assert [r.days_in_regime for r in out] == [1, 2, 3, 4, 5, 6, 7, 8, 1, 2, 3]


def test_missing_scores_reset_and_instruments_are_separate() -> None:
    rows = [row(50.0, 0.0, 0), row(-50.0, 0.0, 0, inst="binance:ETHUSDT"), row(None, 0.0, 1)]
    out = regime_rows(rows, P)
    assert [r.regime for r in out] == ["bull_calm", "bear", None]
    assert out[2].days_in_regime == 0


def test_prefix_equals_full_history() -> None:
    trends = [((i * 37) % 200) - 100.0 for i in range(300)]
    rows = [row(t, (i * 11) % 100 - 50.0, i) for i, t in enumerate(trends)]
    assert regime_rows(rows[:150], P) == regime_rows(rows, P)[:150]


def test_transition_matrix_and_spells() -> None:
    seq = ["bull_calm", "bull_calm", "bear", None, "bear", "range", "range", "range"]
    m = transition_matrix(seq)
    assert m["bull_calm"]["bull_calm"] == pytest.approx(0.5)
    assert m["bull_calm"]["bear"] == pytest.approx(0.5)
    assert m["bear"]["range"] == pytest.approx(1.0)  # the gap (None) is skipped
    assert m["range"]["range"] == pytest.approx(1.0)
    assert sum(m["euphoria"].values()) == 0.0  # never seen
    assert set(m) == set(REGIMES)
    assert spells(seq) == [("bull_calm", 0, 2), ("bear", 2, 1), ("bear", 4, 1), ("range", 5, 3)]
