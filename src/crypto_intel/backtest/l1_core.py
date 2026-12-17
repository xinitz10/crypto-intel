"""L1 — core BTC/ETH holding with tolerance bands (card: docs/strategy_cards/L1_core_allocation.md).

The long sleeve keeps a fixed slice in BTC and ETH (17.5% each, the rest in USDT, so no
asset ever targets more than the 20% cap of DECISIONS_LOG #13). At every daily close it
checks both weights; when either leaves the band [15%, 20%] it rebalances both back to
the target, selling first and buying only after the sells filled. The fair comparison is
the same weights rebalanced every calendar month. Both reuse the benchmark runner, so
they pay the same fees, slippage and exchange filters and execute at the next open.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from crypto_intel.backtest.benchmarks import (
    Benchmark,
    BenchmarkResult,
    _Runner,  # pyright: ignore[reportPrivateUsage]
)
from crypto_intel.core.costs import CostModel
from crypto_intel.core.events import Event
from crypto_intel.core.symbol_rules import SymbolRules
from crypto_intel.data.sources import HistoricalBarSource

ZERO = Decimal(0)
SYMBOLS = {"BTCUSDT", "ETHUSDT"}
CAP = Decimal("0.20")  # DECISIONS_LOG #13: at most 20% of a sleeve in any asset


@dataclass(frozen=True)
class L1Params:
    target: Decimal = Decimal("0.175")
    lower: Decimal = Decimal("0.15")
    upper: Decimal = CAP

    def __post_init__(self) -> None:
        if not ZERO < self.lower < self.target <= self.upper <= CAP:
            raise ValueError(
                "L1 precisa de 0 < banda inferior < alvo ≤ banda superior ≤ 20%"
                f" (recebeu {self.lower} / {self.target} / {self.upper})"
            )

    def label(self) -> str:
        return f"alvo {self.target * 100:g}%, banda {self.lower * 100:g}% a {self.upper * 100:g}%"


@dataclass
class L1Stats:
    """What the weights did, measured at every daily close."""

    days: int = 0
    days_above_cap: int = 0
    max_weight: Decimal = ZERO
    triggers: list[datetime] = field(default_factory=list[datetime])


class _FixedWeights(_Runner):
    """Same weights for both coins; the base runner rebalances every calendar month."""

    def __init__(
        self,
        source: HistoricalBarSource,
        rules: Mapping[str, SymbolRules],
        costs: CostModel,
        capital: Decimal,
        target: Decimal,
        tag: str,
    ) -> None:
        super().__init__(Benchmark.FIFTY_FIFTY, source, rules, costs, capital)
        self.target = target
        self.tag = tag
        self.stats = L1Stats()

    def _target(self, symbol: str) -> Decimal:
        return self.target

    def _weights(self) -> dict[str, Decimal]:
        equity = self.ledger.equity(self._prices())
        if equity <= 0:
            return {}
        return {
            symbol: self.ledger.balance(self.ledger.base_asset(inst))
            * self.state.closes[inst]
            / equity
            for inst, symbol in self.symbols.items()
        }

    def _observe(self) -> dict[str, Decimal]:
        weights = self._weights()
        if self.curve_has_position() and weights:
            top = max(weights.values())
            self.stats.days += 1
            self.stats.max_weight = max(self.stats.max_weight, top)
            if top > CAP:
                self.stats.days_above_cap += 1
        return weights

    def _decide(self, time: datetime, bar_open: datetime) -> list[Event]:
        self._observe()
        return super()._decide(time, bar_open)


class _L1Runner(_FixedWeights):
    def __init__(
        self,
        source: HistoricalBarSource,
        rules: Mapping[str, SymbolRules],
        costs: CostModel,
        capital: Decimal,
        params: L1Params,
    ) -> None:
        super().__init__(source, rules, costs, capital, params.target, "l1")
        self.params = params

    def _decide(self, time: datetime, bar_open: datetime) -> list[Event]:
        weights = self._observe()
        state = self.state
        if state.pending_buys:
            if self.outstanding:
                return []
            state.pending_buys = False
            return self._buys(time)
        if self.outstanding:
            return []
        if self.curve_has_position() and all(
            self.params.lower <= w <= self.params.upper for w in weights.values()
        ):
            return []
        if self.curve_has_position():
            self.stats.triggers.append(time)
        self.rebalances += 1
        sells = self._sells(time)
        if sells:
            state.pending_buys = True
            return sells
        return self._buys(time)


@dataclass
class L1Run:
    result: BenchmarkResult
    stats: L1Stats


def _check(source: HistoricalBarSource, rules: Mapping[str, SymbolRules]) -> None:
    have = {inst.split(":", 1)[1] for inst in source.instruments}
    if have != SYMBOLS:
        raise ValueError(f"L1 v1 usa BTCUSDT e ETHUSDT, recebeu {sorted(have)}")
    missing = sorted(s for s in SYMBOLS if s not in rules)
    if missing:
        raise ValueError(f"sem regras de negociação para {missing}")


def run_l1(
    *,
    source: HistoricalBarSource,
    rules: Mapping[str, SymbolRules],
    costs: CostModel,
    capital: Decimal,
    params: L1Params | None = None,
) -> L1Run:
    """Bands strategy on daily BTCUSDT and ETHUSDT bars."""
    _check(source, rules)
    runner = _L1Runner(source, rules, costs, capital, params or L1Params())
    return L1Run(runner.run(), runner.stats)


def run_monthly(
    *,
    source: HistoricalBarSource,
    rules: Mapping[str, SymbolRules],
    costs: CostModel,
    capital: Decimal,
    target: Decimal = L1Params().target,
) -> L1Run:
    """The comparison: the same weights rebalanced at the start of every month."""
    _check(source, rules)
    runner = _FixedWeights(source, rules, costs, capital, target, "l1-mensal")
    return L1Run(runner.run(), runner.stats)
