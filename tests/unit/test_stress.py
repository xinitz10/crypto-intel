"""Daily stress test (F4.09): each SPEC section 11 scenario on the current portfolio."""

from __future__ import annotations

from decimal import Decimal

import pytest

from crypto_intel.risk.stress import stress_portfolio, worst

D = Decimal


def test_scenarios_on_a_mixed_portfolio() -> None:
    res = stress_portfolio(
        D("5000"), {"BTC": D("0.05"), "ETH": D("1")}, {"BTC": D("40000"), "ETH": D("2000")}
    )
    by = {r.key: r for r in res}
    # total = 5000 + 2000 + 2000 = 9000
    assert by["btc_30"].loss == D("600") and by["btc_30"].share == D("600") / D("9000")
    assert by["alts_50"].loss == D("1000")
    assert by["all_30"].loss == D("1200")
    assert by["depeg_10"].loss == D("500")
    assert by["exchange_frozen"].loss == D("9000") and not by["exchange_frozen"].market
    assert by["funding"].loss == 0 and not by["funding"].market
    w = worst(res)
    assert w is not None and w.key == "all_30"


def test_all_cash_only_fears_the_depeg() -> None:
    res = stress_portfolio(D("4000"), {}, {})
    w = worst(res)
    assert w is not None and w.key == "depeg_10" and w.loss == D("400")
    assert {r.key for r in res if r.market and r.loss == 0} == {"btc_30", "alts_50", "all_30"}


def test_zero_quantities_need_no_price_but_missing_prices_fail_closed() -> None:
    assert stress_portfolio(D("10"), {"PEPE": D(0)}, {})[0].loss == 0
    with pytest.raises(ValueError, match="sem preço para ETH"):
        stress_portfolio(D("10"), {"ETH": D("1")}, {})


def test_empty_portfolio_has_zero_shares() -> None:
    assert all(r.share == 0 for r in stress_portfolio(D(0), {}, {}))
