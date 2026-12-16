"""Equal basket of the universe (M2 benchmark): monthly rebuild, drifts in between."""

from datetime import UTC, datetime, timedelta

import pytest

from crypto_intel.backtest.universe_basket import equal_basket

D0 = datetime(2024, 1, 1, tzinfo=UTC)


def test_drifts_within_the_month_and_rebuilds_on_the_first() -> None:
    days = [D0 + timedelta(days=i) for i in range(4)]
    closes = {
        "A": {days[0]: 10.0, days[1]: 20.0, days[2]: 20.0, days[3]: 40.0},
        "B": {days[0]: 10.0, days[1]: 10.0, days[2]: 10.0, days[3]: 10.0},
    }
    months = [(days[0], frozenset({"A", "B"})), (days[2], frozenset({"B"}))]
    curve = equal_basket(closes, months, days, capital=100.0)
    eq = [round(p.equity, 6) for p in curve]
    # day 1: A doubles -> 50*2 + 50 = 150; day 2: all in B; day 3: A's jump no longer counts
    assert eq == [100.0, 150.0, 150.0, 150.0]
    assert all(p.invested for p in curve)


def test_coin_without_candle_keeps_its_last_price_and_empty_months_stay_cash() -> None:
    days = [D0 + timedelta(days=i) for i in range(3)]
    closes = {"A": {days[0]: 10.0, days[2]: 5.0}}
    curve = equal_basket(closes, [(days[0], frozenset({"A"}))], days, capital=100.0)
    assert [p.equity for p in curve] == pytest.approx([100.0, 100.0, 50.0])
    cash = equal_basket(closes, [(days[0], frozenset({"Z"}))], days, capital=100.0)
    assert [p.equity for p in cash] == [100.0, 100.0, 100.0]
    assert not any(p.invested for p in cash)
