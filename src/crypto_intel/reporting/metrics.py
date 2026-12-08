"""Performance metrics for backtests (F2.10, SPEC 10.3).

Pure functions over an equity curve and a list of closed trades. Research code:
values are floats (money stays Decimal in the ledger; it is converted here only to
measure). Conventions, chosen once and used everywhere:

- Returns are time-weighted (TWR): a deposit or withdrawal is removed before the
  period return is computed, so an equity curve that grows only because of
  deposits has zero return (SPEC 10.3).
- Return statistics (volatility, Sharpe, Sortino, VaR/CVaR, skew, kurtosis, tail
  ratio, beta) use **daily** returns, the last point of each UTC day, and
  annualise with 365 days (crypto trades every day). Risk-free rate is zero.
- Drawdown and Ulcer Index use every point of the curve (intraday lows count).
- VaR and CVaR are historical and reported as positive losses (0.03 = 3%).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise

DAYS_PER_YEAR = 365.0
SECONDS_PER_YEAR = 365.25 * 86_400
_EPSILON = timedelta(microseconds=1)


@dataclass(frozen=True)
class EquityPoint:
    """Equity at ``time``; ``flow`` is money deposited (+) or withdrawn (-) at ``time``."""

    time: datetime
    equity: float
    flow: float = 0.0
    invested: bool = False


@dataclass(frozen=True)
class TradeRecord:
    """One closed round trip, net of costs."""

    entry_time: datetime
    exit_time: datetime
    pnl: float
    entry_notional: float
    exit_notional: float
    costs: float
    risk_amount: float | None = None

    @property
    def return_pct(self) -> float:
        return self.pnl / self.entry_notional if self.entry_notional else 0.0

    @property
    def r_multiple(self) -> float | None:
        return self.pnl / self.risk_amount if self.risk_amount else None


@dataclass(frozen=True)
class Drawdown:
    depth: float
    peak_time: datetime | None
    trough_time: datetime | None
    duration: timedelta


@dataclass(frozen=True)
class EquityMetrics:
    start: datetime
    end: datetime
    total_return: float
    cagr: float
    volatility: float
    sharpe: float | None
    sortino: float | None
    calmar: float | None
    max_drawdown: Drawdown
    ulcer_index: float
    var95: float
    cvar95: float
    var99: float
    cvar99: float
    skew: float | None
    excess_kurtosis: float | None
    tail_ratio: float | None
    exposure: float
    days: int


@dataclass(frozen=True)
class TradeMetrics:
    count: int
    hit_rate: float | None
    payoff: float | None
    profit_factor: float | None
    expectancy_pct: float | None
    expectancy_r: float | None
    avg_holding: timedelta | None
    top5_share: float | None
    total_costs: float
    costs_share_of_gross: float | None
    turnover_per_year: float | None


# --- returns --------------------------------------------------------------------


def period_returns(points: Sequence[EquityPoint]) -> list[float]:
    """Time-weighted return of each step: flows at a point are removed before measuring."""
    out: list[float] = []
    for prev, cur in pairwise(points):
        if prev.equity <= 0:
            raise ValueError(f"patrimônio não positivo em {prev.time:%Y-%m-%d %H:%M}")
        out.append((cur.equity - cur.flow) / prev.equity - 1.0)
    return out


def _bucket_day(time: datetime) -> date:
    """UTC day a point belongs to; a candle closing exactly at 00:00 belongs to the day before."""
    return (time - _EPSILON).date()


def daily_points(points: Sequence[EquityPoint]) -> list[EquityPoint]:
    """Last point of each UTC day; flows of the day are summed onto it."""
    by_day: dict[date, EquityPoint] = {}
    flows: dict[date, float] = {}
    for p in points:
        day = _bucket_day(p.time)
        by_day[day] = p
        flows[day] = flows.get(day, 0.0) + p.flow
    return [EquityPoint(p.time, p.equity, flows[d], p.invested) for d, p in sorted(by_day.items())]


def twr(points: Sequence[EquityPoint]) -> float:
    growth = 1.0
    for r in period_returns(points):
        growth *= 1.0 + r
    return growth - 1.0


def years_between(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / SECONDS_PER_YEAR


def cagr(total_return: float, years: float) -> float:
    if years <= 0:
        raise ValueError("período vazio")
    if total_return <= -1.0:
        return -1.0
    return (1.0 + total_return) ** (1.0 / years) - 1.0


# --- simple statistics ------------------------------------------------------------


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def _std(xs: Sequence[float]) -> float:
    """Sample standard deviation (n - 1)."""
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def quantile(xs: Sequence[float], q: float) -> float:
    """Linear interpolation between order statistics (same as numpy's default)."""
    if not xs:
        raise ValueError("lista vazia")
    s = sorted(xs)
    pos = q * (len(s) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def skewness(xs: Sequence[float]) -> float | None:
    """Population skewness (biased, like ``scipy.stats.skew`` default)."""
    if len(xs) < 3:
        return None
    m = _mean(xs)
    m2 = sum((x - m) ** 2 for x in xs) / len(xs)
    if m2 == 0:
        return None
    m3 = sum((x - m) ** 3 for x in xs) / len(xs)
    return m3 / m2**1.5


def excess_kurtosis(xs: Sequence[float]) -> float | None:
    """Population excess kurtosis (normal = 0, like ``scipy.stats.kurtosis`` default)."""
    if len(xs) < 4:
        return None
    m = _mean(xs)
    m2 = sum((x - m) ** 2 for x in xs) / len(xs)
    if m2 == 0:
        return None
    m4 = sum((x - m) ** 4 for x in xs) / len(xs)
    return m4 / m2**2 - 3.0


def var_cvar(returns: Sequence[float], level: float) -> tuple[float, float]:
    """Historical VaR and CVaR at ``level`` (0.95, 0.99), as positive losses."""
    cut = quantile(returns, 1.0 - level)
    tail = [r for r in returns if r <= cut]
    return -cut, -_mean(tail)


def tail_ratio(returns: Sequence[float]) -> float | None:
    """|95th percentile| / |5th percentile|: above 1 means fatter right tail."""
    left = abs(quantile(returns, 0.05))
    return abs(quantile(returns, 0.95)) / left if left else None


def sharpe(returns: Sequence[float], periods_per_year: float = DAYS_PER_YEAR) -> float | None:
    sd = _std(returns)
    return _mean(returns) / sd * math.sqrt(periods_per_year) if sd else None


def sortino(returns: Sequence[float], periods_per_year: float = DAYS_PER_YEAR) -> float | None:
    downside = math.sqrt(sum(min(r, 0.0) ** 2 for r in returns) / len(returns))
    return _mean(returns) / downside * math.sqrt(periods_per_year) if downside else None


def rolling_sharpe(
    returns: Sequence[float], window: int, periods_per_year: float = DAYS_PER_YEAR
) -> list[float | None]:
    """Sharpe over the last ``window`` returns, one value per return (None until full)."""
    return [
        sharpe(returns[i + 1 - window : i + 1], periods_per_year) if i + 1 >= window else None
        for i in range(len(returns))
    ]


def beta_correlation(
    returns: Sequence[float], benchmark: Sequence[float]
) -> tuple[float | None, float | None]:
    if len(returns) != len(benchmark):
        raise ValueError("séries de tamanhos diferentes")
    if len(returns) < 2:
        return None, None
    ma, mb = _mean(returns), _mean(benchmark)
    cov = sum((a - ma) * (b - mb) for a, b in zip(returns, benchmark, strict=True))
    va = sum((a - ma) ** 2 for a in returns)
    vb = sum((b - mb) ** 2 for b in benchmark)
    beta = cov / vb if vb else None
    corr = cov / math.sqrt(va * vb) if va and vb else None
    return beta, corr


# --- drawdown ---------------------------------------------------------------------


def _wealth_index(points: Sequence[EquityPoint]) -> list[float]:
    wealth = [1.0]
    for r in period_returns(points):
        wealth.append(wealth[-1] * (1.0 + r))
    return wealth


def max_drawdown(points: Sequence[EquityPoint]) -> Drawdown:
    """Deepest fall from a peak (flow-adjusted) and the longest time below a previous peak."""
    wealth = _wealth_index(points)
    peak, peak_i = wealth[0], 0
    depth, d_peak, d_trough = 0.0, None, None
    longest = timedelta(0)
    for i, w in enumerate(wealth):
        if w >= peak:
            peak, peak_i = w, i
        else:
            dd = 1.0 - w / peak
            if dd > depth:
                depth, d_peak, d_trough = dd, points[peak_i].time, points[i].time
        longest = max(longest, points[i].time - points[peak_i].time)
    return Drawdown(depth, d_peak, d_trough, longest)


def ulcer_index(points: Sequence[EquityPoint]) -> float:
    """Root mean square of the drawdown at every point (depth and length both count)."""
    wealth = _wealth_index(points)
    peak = wealth[0]
    acc = 0.0
    for w in wealth:
        peak = max(peak, w)
        acc += (1.0 - w / peak) ** 2
    return math.sqrt(acc / len(wealth))


def monthly_returns(points: Sequence[EquityPoint]) -> dict[tuple[int, int], float]:
    """Time-weighted return of each calendar month (UTC; a 00:00 close counts in the day before)."""
    out: dict[tuple[int, int], float] = {}
    for cur, r in zip(points[1:], period_returns(points), strict=True):
        day = _bucket_day(cur.time)
        key = (day.year, day.month)
        out[key] = (1.0 + out.get(key, 0.0)) * (1.0 + r) - 1.0
    return out


def exposure(points: Sequence[EquityPoint]) -> float:
    """Fraction of the elapsed time spent with a position open."""
    total = (points[-1].time - points[0].time).total_seconds()
    if total <= 0:
        return 0.0
    held = sum(
        (cur.time - prev.time).total_seconds() for prev, cur in pairwise(points) if prev.invested
    )
    return held / total


# --- money-weighted return ----------------------------------------------------------


def xirr(cashflows: Sequence[tuple[datetime, float]]) -> float | None:
    """Annual rate that makes the investor's cash flows sum to zero.

    Sign convention of the investor: money put in is negative, money taken out (and
    the final value) is positive. Solved by bisection; None if there is no sign change.
    """
    if not cashflows:
        return None
    t0 = min(t for t, _ in cashflows)

    def npv(rate: float) -> float:
        return sum(a / (1.0 + rate) ** years_between(t0, t) for t, a in cashflows)

    lo, hi = -0.9999, 1.0
    while npv(hi) > 0 and hi < 1e6:
        hi *= 2.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2.0
        f_mid = npv(mid)
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
        if hi - lo < 1e-12:
            break
    return (lo + hi) / 2.0


def investor_cashflows(points: Sequence[EquityPoint]) -> list[tuple[datetime, float]]:
    """Flows from the investor's side: the first equity is the initial deposit."""
    flows = [(points[0].time, -points[0].equity)]
    flows += [(p.time, -p.flow) for p in points[1:] if p.flow]
    flows.append((points[-1].time, points[-1].equity))
    return flows


# --- aggregates -------------------------------------------------------------------


def equity_metrics(points: Sequence[EquityPoint]) -> EquityMetrics:
    if len(points) < 2:
        raise ValueError("curva de patrimônio precisa de pelo menos 2 pontos")
    for prev, cur in pairwise(points):
        if cur.time <= prev.time:
            raise ValueError(f"curva fora de ordem em {cur.time:%Y-%m-%d %H:%M}")
    daily = daily_points(points)
    d_ret = period_returns(daily) if len(daily) > 1 else []
    total = twr(points)
    growth = cagr(total, years_between(points[0].time, points[-1].time))
    dd = max_drawdown(points)
    has_dist = len(d_ret) >= 2
    var95, cvar95 = var_cvar(d_ret, 0.95) if has_dist else (0.0, 0.0)
    var99, cvar99 = var_cvar(d_ret, 0.99) if has_dist else (0.0, 0.0)
    return EquityMetrics(
        start=points[0].time,
        end=points[-1].time,
        total_return=total,
        cagr=growth,
        volatility=_std(d_ret) * math.sqrt(DAYS_PER_YEAR),
        sharpe=sharpe(d_ret) if has_dist else None,
        sortino=sortino(d_ret) if has_dist else None,
        calmar=growth / dd.depth if dd.depth else None,
        max_drawdown=dd,
        ulcer_index=ulcer_index(points),
        var95=var95,
        cvar95=cvar95,
        var99=var99,
        cvar99=cvar99,
        skew=skewness(d_ret),
        excess_kurtosis=excess_kurtosis(d_ret),
        tail_ratio=tail_ratio(d_ret) if has_dist else None,
        exposure=exposure(points),
        days=len(d_ret),
    )


def trade_metrics(
    trades: Sequence[TradeRecord], *, average_equity: float | None = None, years: float = 0.0
) -> TradeMetrics:
    n = len(trades)
    costs = sum(t.costs for t in trades)
    if n == 0:
        return TradeMetrics(0, None, None, None, None, None, None, None, costs, None, None)
    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [t.pnl for t in trades if t.pnl < 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    payoff = (gross_win / len(wins)) / (gross_loss / len(losses)) if wins and losses else None
    r_values = [r for r in (t.r_multiple for t in trades) if r is not None]
    net = sum(t.pnl for t in trades)
    top5 = sum(sorted((t.pnl for t in trades), reverse=True)[:5])
    gross = net + costs
    traded = sum(t.entry_notional + t.exit_notional for t in trades)
    turnover = traded / average_equity / years if average_equity and years > 0 else None
    return TradeMetrics(
        count=n,
        hit_rate=len(wins) / n,
        payoff=payoff,
        profit_factor=gross_win / gross_loss if gross_loss else None,
        expectancy_pct=_mean([t.return_pct for t in trades]),
        expectancy_r=_mean(r_values) if len(r_values) == n else None,
        avg_holding=sum((t.exit_time - t.entry_time for t in trades), timedelta(0)) / n,
        top5_share=top5 / net if net > 0 else None,
        total_costs=costs,
        costs_share_of_gross=costs / gross if gross > 0 else None,
        turnover_per_year=turnover,
    )
