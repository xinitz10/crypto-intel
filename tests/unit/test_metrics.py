"""Performance metrics (F2.10): every expected value below was computed by hand."""

import math
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from crypto_intel.reporting import metrics as m
from crypto_intel.reporting.summary import equity_lines, monthly_table, trade_lines

T0 = datetime(2026, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def curve(*values: float, flows: dict[int, float] | None = None) -> list[m.EquityPoint]:
    flows = flows or {}
    return [m.EquityPoint(T0 + i * DAY, v, flows.get(i, 0.0), True) for i, v in enumerate(values)]


def test_twr_removes_deposits() -> None:
    # 100 -> +10% -> deposit 100 -> 210 -> +5% -> 220.5
    pts = curve(100, 210, 220.5, flows={1: 100})
    assert m.period_returns(pts) == pytest.approx([0.10, 0.05])
    assert m.twr(pts) == pytest.approx(0.155)
    # growth that comes only from a deposit is not return
    assert m.twr(curve(100, 200, 200, flows={1: 100})) == pytest.approx(0.0)


def test_twr_rejects_non_positive_equity() -> None:
    with pytest.raises(ValueError, match="não positivo"):
        m.period_returns(curve(0, 10))


def test_cagr() -> None:
    assert m.cagr(0.21, 2.0) == pytest.approx(0.10)
    assert m.cagr(-1.0, 1.0) == -1.0
    with pytest.raises(ValueError):
        m.cagr(0.1, 0.0)


def test_max_drawdown_and_duration() -> None:
    dd = m.max_drawdown(curve(100, 120, 90, 100, 130))
    assert dd.depth == pytest.approx(0.25)  # 120 -> 90
    assert dd.peak_time == T0 + DAY
    assert dd.trough_time == T0 + 2 * DAY
    assert dd.duration == 2 * DAY  # below 120 from day 1 until day 4
    flat = m.max_drawdown(curve(100, 110, 120))
    assert flat.depth == 0.0
    assert flat.peak_time is None
    assert flat.duration == timedelta(0)


def test_drawdown_ignores_withdrawals() -> None:
    # withdrawing 50 is not a loss
    assert m.max_drawdown(curve(100, 50, 55, flows={1: -50})).depth == 0.0


def test_ulcer_index() -> None:
    # drawdowns 0, 0, 0.25, 1/6, 0
    expected = math.sqrt((0.25**2 + (1 / 6) ** 2) / 5)
    assert m.ulcer_index(curve(100, 120, 90, 100, 130)) == pytest.approx(expected)


def test_quantile_matches_linear_interpolation() -> None:
    assert m.quantile([4, 1, 3, 2], 0.25) == pytest.approx(1.75)
    assert m.quantile([5.0], 0.5) == 5.0
    with pytest.raises(ValueError):
        m.quantile([], 0.5)


def test_var_cvar() -> None:
    rets = [-0.10, -0.05] + [0.01] * 18
    var, cvar = m.var_cvar(rets, 0.95)
    assert var == pytest.approx(0.0525)  # -0.10 + 0.95 * 0.05
    assert cvar == pytest.approx(0.10)


def test_sharpe_sortino() -> None:
    rets = [0.01, -0.01, 0.02, 0.0]
    sd = math.sqrt(5e-4 / 3)
    assert m.sharpe(rets) == pytest.approx(0.005 / sd * math.sqrt(365))
    assert m.sortino(rets) == pytest.approx(math.sqrt(365))  # downside dev = 0.005
    assert m.sharpe([0.01, 0.01]) is None
    assert m.sortino([0.01, 0.02]) is None


def test_rolling_sharpe() -> None:
    out = m.rolling_sharpe([0.01, -0.01, 0.02, 0.0], window=2)
    assert out[0] is None
    assert out[1] == pytest.approx(0.0)
    assert len(out) == 4


def test_skew_kurtosis_tail() -> None:
    assert m.skewness([-1.0, 0.0, 1.0]) == pytest.approx(0.0)
    assert m.excess_kurtosis([-1.0, 1.0, -1.0, 1.0]) == pytest.approx(-2.0)
    assert m.skewness([1.0, 1.0, 1.0]) is None
    assert m.excess_kurtosis([1.0, 2.0]) is None
    assert m.excess_kurtosis([1.0] * 4) is None
    assert m.skewness([1.0]) is None
    assert m.tail_ratio([-1.0, 0.0, 1.0]) == pytest.approx(1.0)
    assert m.tail_ratio([0.0, 0.0, 1.0]) is None


def test_beta_correlation() -> None:
    bench = [0.01, 0.02, -0.01]
    beta, corr = m.beta_correlation([2 * b for b in bench], bench)
    assert beta == pytest.approx(2.0)
    assert corr == pytest.approx(1.0)
    assert m.beta_correlation([0.1], [0.1]) == (None, None)
    with pytest.raises(ValueError):
        m.beta_correlation([0.1, 0.2], [0.1])


def test_xirr() -> None:
    year = timedelta(days=365.25)
    assert m.xirr([(T0, -100.0), (T0 + year, 110.0)]) == pytest.approx(0.10)
    # DCA: 100 now, 100 in a year, 231 after two years -> 10% a year
    flows = [(T0, -100.0), (T0 + year, -100.0), (T0 + 2 * year, 231.0)]
    assert m.xirr(flows) == pytest.approx(0.10)
    assert m.xirr([]) is None
    assert m.xirr([(T0, -100.0), (T0 + year, -5.0)]) is None


def test_investor_cashflows_and_xirr_equal_cagr_without_flows() -> None:
    pts = [m.EquityPoint(T0, 100.0), m.EquityPoint(T0 + timedelta(days=730.5), 121.0)]
    assert m.investor_cashflows(pts) == [(T0, -100.0), (pts[1].time, 121.0)]
    assert m.xirr(m.investor_cashflows(pts)) == pytest.approx(0.10)
    dca = curve(100, 210, 220, flows={1: 100})
    assert m.investor_cashflows(dca)[1] == (T0 + DAY, -100.0)


def test_monthly_returns() -> None:
    pts = [
        m.EquityPoint(datetime(2026, 1, 31, tzinfo=UTC), 100),
        m.EquityPoint(datetime(2026, 2, 15, tzinfo=UTC), 110),
        m.EquityPoint(datetime(2026, 2, 28, tzinfo=UTC), 121),
        m.EquityPoint(datetime(2026, 3, 1, 12, tzinfo=UTC), 121),
        m.EquityPoint(datetime(2026, 4, 1, tzinfo=UTC), 133.1),  # 00:00 close counts in March
    ]
    out = m.monthly_returns(pts)
    assert out[(2026, 2)] == pytest.approx(0.21)
    assert out[(2026, 3)] == pytest.approx(0.10)
    assert (2026, 4) not in out
    table = monthly_table(out)
    assert table[1].startswith("2026")
    assert "21,0" in table[1]


def test_exposure() -> None:
    pts = [
        m.EquityPoint(T0, 100, invested=False),
        m.EquityPoint(T0 + DAY, 100, invested=True),
        m.EquityPoint(T0 + 2 * DAY, 100, invested=True),
        m.EquityPoint(T0 + 3 * DAY, 100, invested=False),
    ]
    assert m.exposure(pts) == pytest.approx(2 / 3)
    assert m.exposure([pts[0], pts[0]]) == 0.0


def test_daily_points_keep_last_of_day_and_sum_flows() -> None:
    pts = [
        m.EquityPoint(T0 + timedelta(hours=1), 100),
        m.EquityPoint(T0 + timedelta(hours=5), 150, flow=50),
        m.EquityPoint(T0 + timedelta(hours=9), 160, flow=10),
        m.EquityPoint(T0 + DAY, 165),  # closes at 00:00: still day 1
        m.EquityPoint(T0 + DAY + timedelta(hours=1), 170),
    ]
    daily = m.daily_points(pts)
    assert [p.equity for p in daily] == [165, 170]
    assert daily[0].flow == 60


def test_equity_metrics_end_to_end() -> None:
    pts = curve(100, 120, 90, 100, 130)
    out = m.equity_metrics(pts)
    assert out.total_return == pytest.approx(0.30)
    assert out.max_drawdown.depth == pytest.approx(0.25)
    assert out.calmar == pytest.approx(out.cagr / 0.25)
    assert out.days == 4
    assert out.exposure == pytest.approx(1.0)
    lines = equity_lines(out)
    assert "Retorno total (TWR): 30,0%" in lines
    assert any(line.startswith("Queda máxima (drawdown): 25,0% (pico 2026-01-02") for line in lines)
    with pytest.raises(ValueError, match="2 pontos"):
        m.equity_metrics(pts[:1])
    with pytest.raises(ValueError, match="fora de ordem"):
        m.equity_metrics([pts[1], pts[0]])
    short = m.equity_metrics([m.EquityPoint(T0, 100), m.EquityPoint(T0 + DAY, 101)])
    assert short.sharpe is None
    assert short.var95 == 0.0


def trade(pnl: float, exit_notional: float, days: int = 2) -> m.TradeRecord:
    return m.TradeRecord(T0, T0 + days * DAY, pnl, 100.0, exit_notional, 1.0, risk_amount=10.0)


def test_trade_metrics() -> None:
    trades = [trade(20, 120), trade(-10, 90, days=4), trade(10, 110)]
    out = m.trade_metrics(trades, average_equity=100.0, years=2.0)
    assert out.count == 3
    assert out.hit_rate == pytest.approx(2 / 3)
    assert out.payoff == pytest.approx(1.5)  # avg win 15 / avg loss 10
    assert out.profit_factor == pytest.approx(3.0)  # 30 / 10
    assert out.expectancy_pct == pytest.approx((0.2 - 0.1 + 0.1) / 3)
    assert out.expectancy_r == pytest.approx((2 - 1 + 1) / 3)
    assert out.avg_holding == timedelta(days=8 / 3)
    assert out.top5_share == pytest.approx(1.0)  # 3 trades: top 5 = all of the 20 net
    assert out.costs_share_of_gross == pytest.approx(3 / 23)
    assert out.turnover_per_year == pytest.approx(620 / 100 / 2)
    lines = trade_lines(out)
    assert "Trades fechados: 3   Taxa de acerto: 66,7%" in lines
    assert trades[0].return_pct == pytest.approx(0.2)


def test_trade_metrics_edge_cases() -> None:
    empty = m.trade_metrics([])
    assert empty.count == 0
    assert trade_lines(empty) == ["Trades fechados: 0"]
    only_wins = m.trade_metrics([trade(5, 105)])
    assert only_wins.payoff is None
    assert only_wins.profit_factor is None
    assert only_wins.turnover_per_year is None
    no_risk = m.TradeRecord(T0, T0 + DAY, -5.0, 0.0, 95.0, 1.0)
    out = m.trade_metrics([no_risk])
    assert out.expectancy_r is None
    assert out.top5_share is None
    assert no_risk.return_pct == 0.0
    assert no_risk.r_multiple is None


@given(
    st.lists(st.floats(min_value=-0.5, max_value=0.5), min_size=1, max_size=40),
)
def test_drawdown_bounds_and_twr_identity(rets: list[float]) -> None:
    values = [100.0]
    for r in rets:
        values.append(values[-1] * (1 + r))
    pts = curve(*values)
    dd = m.max_drawdown(pts)
    assert 0.0 <= dd.depth < 1.0
    assert 0.0 <= m.ulcer_index(pts) <= dd.depth + 1e-12
    assert m.twr(pts) == pytest.approx(values[-1] / values[0] - 1, rel=1e-9, abs=1e-12)


def test_top5_share_above_all_profit_is_explained() -> None:
    from datetime import timedelta  # noqa: PLC0415

    from crypto_intel.reporting.metrics import TradeMetrics  # noqa: PLC0415
    from crypto_intel.reporting.summary import trade_lines  # noqa: PLC0415

    t = TradeMetrics(40, 0.4, 1.5, 1.01, 0.1, 0.01, timedelta(days=1), 37.0, 1.0, 0.8, 2.0)
    text = "\n".join(trade_lines(t))
    assert "mais que todo o lucro" in text
    assert "3.700" not in text
