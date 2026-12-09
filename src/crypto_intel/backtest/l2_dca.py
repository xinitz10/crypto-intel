"""L2 — smart DCA (strategy card: docs/strategy_cards/L2_smart_dca.md).

The same monthly deposits as the DCA benchmark, but the amount bought each month is
scaled by the Mayer Multiple (price / 200-day average): more when cheap, less when
expensive, nothing and a 10% partial sale in euphoria. Unspent cash waits in the
account. It reuses the benchmark runner, so it pays the same fees, slippage and
exchange filters, and every decision executes at the next bar's open.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from crypto_intel.backtest.benchmarks import (
    Benchmark,
    BenchmarkResult,
    _Runner,  # pyright: ignore[reportPrivateUsage]
    months_in,
)
from crypto_intel.core.costs import CostModel
from crypto_intel.core.events import Event, OrderSide
from crypto_intel.core.symbol_rules import SymbolRules, floor_to_step
from crypto_intel.data.sources import HistoricalBarSource

ZERO = Decimal(0)
RESERVE = Decimal("0.02")  # of the cash, kept for costs and price gaps


@dataclass(frozen=True)
class L2Params:
    window: int = 200
    # (upper bound of the Mayer Multiple, multiplier); above the last bound: euphoria
    bands: tuple[tuple[float, Decimal], ...] = (
        (0.8, Decimal(2)),
        (1.0, Decimal("1.5")),
        (1.5, Decimal(1)),
        (2.4, Decimal("0.5")),
    )
    euphoria_sell: Decimal = Decimal("0.10")

    def multiplier(self, mayer: float) -> Decimal:
        for bound, mult in self.bands:
            if mayer < bound:
                return mult
        return ZERO


@dataclass(frozen=True)
class MonthDecision:
    time: datetime
    mayer: float | None
    multiplier: Decimal
    buy_usdt: Decimal
    sell_fraction: Decimal


class _L2Runner(_Runner):
    def __init__(
        self,
        source: HistoricalBarSource,
        rules: Mapping[str, SymbolRules],
        costs: CostModel,
        capital: Decimal,
        invest_from: datetime,
        params: L2Params,
    ) -> None:
        super().__init__(Benchmark.DCA_BTC, source, rules, costs, capital)
        self.params = params
        self.invest_from = invest_from
        self.monthly = capital / months_in(invest_from, source.end)
        self.closes_hist: deque[float] = deque(maxlen=params.window)
        self.decisions: list[MonthDecision] = []

    def _mark(self) -> None:
        if self.deposited > 0:  # nothing to measure before the first deposit
            super()._mark()
        else:
            self.state.flow = ZERO

    def on_bar(self, event: Event) -> list[Event]:
        out = super().on_bar(event)
        close = self.state.closes.get(next(iter(self.symbols)))
        if close is not None and self.state.seen == set(self.symbols):
            self.closes_hist.append(float(close))  # after deciding: no peeking
        return out

    def _decide(self, time: datetime, bar_open: datetime) -> list[Event]:
        if bar_open < self.invest_from:
            return []
        month = (bar_open.year, bar_open.month)
        new_month = month != self.state.month  # the first bar invested counts as new
        if not new_month or self.outstanding:
            return []
        self.state.month = month
        inst = next(iter(self.symbols))
        price = self.state.closes[inst]
        amount = min(self.monthly, self.capital - self.deposited)
        if amount > 0:
            self._deposit(time, amount)
        hist = [*self.closes_hist, float(price)][-self.params.window :]
        mayer = float(price) / (sum(hist) / len(hist)) if len(hist) == self.params.window else None
        mult = Decimal(1) if mayer is None else self.params.multiplier(mayer)
        rules = self.rules[self.symbols[inst]]
        out: list[Event] = []
        sell = ZERO
        if mayer is not None and mult == 0:
            sell = self.params.euphoria_sell
            held = self.ledger.balance(self.ledger.base_asset(inst))
            qty = floor_to_step(held * sell, rules.step_size)
            if self._tradable(inst, qty):
                out.append(self._intent(time, inst, OrderSide.SELL, qty))
        spend = min(self.monthly * mult, self.ledger.cash * (1 - RESERVE))
        if spend > 0:
            qty = floor_to_step(spend / price, rules.step_size)
            if self._tradable(inst, qty):
                out.append(self._intent(time, inst, OrderSide.BUY, qty))
        self.decisions.append(MonthDecision(time, mayer, mult, spend, sell))
        return out


@dataclass
class L2Result:
    result: BenchmarkResult
    decisions: list[MonthDecision]


def run_l2(
    *,
    source: HistoricalBarSource,
    rules: Mapping[str, SymbolRules],
    costs: CostModel,
    capital: Decimal,
    invest_from: datetime,
    params: L2Params | None = None,
) -> L2Result:
    """``source`` must start ``window`` days before ``invest_from`` for the average."""
    symbols = {inst.split(":", 1)[1] for inst in source.instruments}
    if symbols != {"BTCUSDT"}:
        raise ValueError(f"L2 v1 usa só BTCUSDT, recebeu {sorted(symbols)}")
    if "BTCUSDT" not in rules:
        raise ValueError("sem regras de negociação para ['BTCUSDT']")
    runner = _L2Runner(source, rules, costs, capital, invest_from, params or L2Params())
    return L2Result(runner.run(), runner.decisions)
