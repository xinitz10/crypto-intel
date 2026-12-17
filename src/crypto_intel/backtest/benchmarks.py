"""Benchmarks every strategy must beat after costs (F2.13, SPEC 10.2 item 11).

* ``bh-btc``: buy BTC once with the whole capital and hold.
* ``dca-btc``: split the capital into equal monthly deposits and buy BTC with each.
* ``5050-btc-eth``: half BTC, half ETH, rebalanced at the start of every month.

They run through the same pieces as any strategy (event loop, SimBroker with costs
and exchange filters, Ledger), so they pay the same fees and slippage. Decisions are
taken when every instrument's bar of a timestamp has closed and execute at the next
bar's open. A rebalance sells first and buys only after the sells filled, so a buy
never spends cash that has not arrived yet.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from crypto_intel.backtest.event_loop import EventLoop
from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.costs import CostModel
from crypto_intel.core.events import (
    Bar,
    Event,
    Fill,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
    OrderUpdate,
    SleeveId,
)
from crypto_intel.core.ledger import Ledger
from crypto_intel.core.symbol_rules import SymbolRules, floor_to_step
from crypto_intel.data.sources import HistoricalBarSource
from crypto_intel.execution.adapters.sim_broker import SimBroker
from crypto_intel.reporting.metrics import EquityPoint

SLEEVE = SleeveId.MEDIUM
INVEST_FRACTION = Decimal("0.98")  # 2% stays in cash for costs and price gaps
ZERO = Decimal(0)


class Benchmark(StrEnum):
    BUY_AND_HOLD_BTC = "bh-btc"
    DCA_BTC = "dca-btc"
    FIFTY_FIFTY = "5050-btc-eth"

    @property
    def label(self) -> str:
        return {
            Benchmark.BUY_AND_HOLD_BTC: "Comprar e segurar BTC",
            Benchmark.DCA_BTC: "Aportes mensais em BTC (DCA)",
            Benchmark.FIFTY_FIFTY: "50/50 BTC/ETH rebalanceado todo mês",
        }[self]

    @property
    def weights(self) -> dict[str, Decimal]:
        if self is Benchmark.FIFTY_FIFTY:
            return {"BTCUSDT": Decimal("0.5"), "ETHUSDT": Decimal("0.5")}
        return {"BTCUSDT": Decimal(1)}


@dataclass
class BenchmarkResult:
    benchmark: Benchmark
    ledger: Ledger
    curve: list[EquityPoint]
    fills: list[Fill]
    log_hash: str
    rejections: list[str]
    deposited: Decimal
    rebalances: int = 0
    same_bar_fills: int = 0
    traded_notional: Decimal = field(default=ZERO)
    intents: list[OrderIntent] = field(default_factory=list[OrderIntent])


@dataclass
class _State:
    time: datetime | None = None
    closes: dict[str, Decimal] = field(default_factory=dict[str, Decimal])
    seen: set[str] = field(default_factory=set[str])
    month: tuple[int, int] | None = None
    pending_buys: bool = False
    orders: int = 0
    flow: Decimal = ZERO


def months_in(start: datetime, end: datetime) -> int:
    """Calendar months from ``start`` (inclusive) to ``end`` (exclusive)."""
    count = (end.year - start.year) * 12 + end.month - start.month
    return max(count + (1 if end.day > 1 or end.hour or end.minute else 0), 1)


class _Runner:
    def __init__(
        self,
        benchmark: Benchmark,
        source: HistoricalBarSource,
        rules: Mapping[str, SymbolRules],
        costs: CostModel,
        capital: Decimal,
    ) -> None:
        self.benchmark = benchmark
        self.tag = benchmark.value  # names the orders; subclasses give their own
        self.source = source
        self.rules = rules
        self.broker = SimBroker(costs, rules)
        self.ledger = Ledger(SLEEVE)
        self.symbols = {inst: inst.split(":", 1)[1] for inst in source.instruments}
        self.capital = capital
        self.monthly = (
            capital / months_in(source.start, source.end)
            if benchmark is Benchmark.DCA_BTC
            else ZERO
        )
        self.state = _State()
        self.curve: list[EquityPoint] = []
        self.fills: list[Fill] = []
        self.rejections: list[str] = []
        self.rebalances = 0
        self.same_bar = 0
        self.traded = ZERO
        self.deposited = ZERO
        self.decided_at: dict[str, datetime] = {}
        # Orders whose fills are not all booked yet. Fills of a bar are booked after the
        # bars of that time, so the broker's own list empties one step too early.
        self.outstanding: set[str] = set()
        self.intents: list[OrderIntent] = []

    # -- money ---------------------------------------------------------------------

    def _deposit(self, time: datetime, amount: Decimal) -> None:
        self.ledger.deposit(time, "USDT", amount)
        self.deposited += amount
        self.state.flow += amount

    def _prices(self) -> dict[str, Decimal]:
        return {self.ledger.base_asset(inst): price for inst, price in self.state.closes.items()}

    def _mark(self) -> None:
        time = self.state.time
        if time is None:
            return
        equity = self.ledger.equity(self._prices())
        invested = any(self.ledger.balance(self.ledger.base_asset(i)) > 0 for i in self.symbols)
        # The first point is the initial deposit itself, never a flow (TWR convention).
        flow = float(self.state.flow) if self.curve else 0.0
        self.curve.append(EquityPoint(time, float(equity), flow, invested))
        self.state.flow = ZERO

    # -- orders ----------------------------------------------------------------------

    def _intent(self, time: datetime, inst: str, side: OrderSide, qty: Decimal) -> OrderIntent:
        self.state.orders += 1
        n = self.state.orders
        coid = f"{SLEEVE.value}-{self.tag}-{n}"
        self.decided_at[coid] = time
        self.outstanding.add(coid)
        intent = OrderIntent(
            event_id=f"intent:{coid}",
            event_time=time,
            available_time=time,
            client_order_id=coid,
            sleeve=SLEEVE,
            instrument=inst,
            side=side,
            order_type=OrderType.MARKET,
            quantity=qty,
            risk_decision_id=f"benchmark-{n}",
        )
        self.intents.append(intent)
        return intent

    def _tradable(self, inst: str, qty: Decimal) -> bool:
        rules = self.rules[self.symbols[inst]]
        return qty >= rules.min_qty and qty * self.state.closes[inst] >= rules.min_notional

    def _target(self, symbol: str) -> Decimal:
        """Fraction of the equity this symbol should hold after a rebalance."""
        return INVEST_FRACTION * self.benchmark.weights[symbol]

    def _sells(self, time: datetime) -> list[Event]:
        equity = self.ledger.equity(self._prices())
        out: list[Event] = []
        for inst, symbol in self.symbols.items():
            target = equity * self._target(symbol)
            held = self.ledger.balance(self.ledger.base_asset(inst))
            excess = held * self.state.closes[inst] - target
            if excess <= 0:
                continue
            qty = floor_to_step(excess / self.state.closes[inst], self.rules[symbol].step_size)
            if self._tradable(inst, qty):
                out.append(self._intent(time, inst, OrderSide.SELL, qty))
        return out

    def _buys(self, time: datetime) -> list[Event]:
        prices = self._prices()
        equity = self.ledger.equity(prices)
        wants: dict[str, Decimal] = {}
        for inst, symbol in self.symbols.items():
            target = equity * self._target(symbol)
            held = self.ledger.balance(self.ledger.base_asset(inst)) * self.state.closes[inst]
            if target > held:
                wants[inst] = target - held
        spendable = self.ledger.cash - equity * (1 - INVEST_FRACTION)
        total = sum(wants.values(), ZERO)
        if total <= 0 or spendable <= 0:
            return []
        scale = min(Decimal(1), spendable / total)
        out: list[Event] = []
        for inst, value in wants.items():
            symbol = self.symbols[inst]
            qty = floor_to_step(
                value * scale / self.state.closes[inst], self.rules[symbol].step_size
            )
            if self._tradable(inst, qty):
                out.append(self._intent(time, inst, OrderSide.BUY, qty))
        return out

    # -- decisions -------------------------------------------------------------------

    def _decide(self, time: datetime, bar_open: datetime) -> list[Event]:
        # The month of the candle, not of its close: a candle closing at 00:00 on the
        # 1st still belongs to the month before.
        month = (bar_open.year, bar_open.month)
        new_month = month != self.state.month
        self.state.month = month
        if self.state.pending_buys and not self.outstanding:
            self.state.pending_buys = False
            return self._buys(time)
        if not new_month or self.outstanding:
            return []
        if self.benchmark is Benchmark.BUY_AND_HOLD_BTC:
            return self._buys(time) if not self.curve_has_position() else []
        if self.benchmark is Benchmark.DCA_BTC:
            remaining = self.capital - self.deposited
            amount = min(self.monthly, remaining)
            if amount > 0:
                self._deposit(time, amount)
            return self._buys(time)
        self.rebalances += 1
        sells = self._sells(time)
        if sells:
            self.state.pending_buys = True
            return sells
        return self._buys(time)

    def curve_has_position(self) -> bool:
        return any(self.ledger.balance(self.ledger.base_asset(i)) > 0 for i in self.symbols)

    # -- handlers --------------------------------------------------------------------

    def on_bar(self, event: Event) -> list[Event]:
        if not isinstance(event, Bar):
            return []
        state = self.state
        if state.time is not None and event.event_time != state.time:
            self._mark()
            state.seen.clear()
        state.time = event.event_time
        out: list[Event] = list(self.broker.on_bar(event))
        state.closes[event.instrument] = event.close
        state.seen.add(event.instrument)
        if state.seen == set(self.symbols):
            out += self._decide(event.available_time, event.open_time)
        return out

    def on_intent(self, event: Event) -> list[Event]:
        return self.broker.submit(event) if isinstance(event, OrderIntent) else []

    def on_fill(self, event: Event) -> None:
        if not isinstance(event, Fill):
            return
        if event.event_time <= self.decided_at[event.client_order_id]:
            self.same_bar += 1
        self.fills.append(event)
        self.traded += event.notional
        self.ledger.apply_fill(event)

    def on_update(self, event: Event) -> None:
        if not isinstance(event, OrderUpdate):
            return
        if event.status is OrderStatus.REJECTED:
            self.rejections.append(event.reason or "?")
        if event.status.is_final:
            self.outstanding.discard(event.client_order_id)

    def run(self) -> BenchmarkResult:
        loop = EventLoop(SimulatedClock(self.source.start))
        if self.benchmark is not Benchmark.DCA_BTC:
            self._deposit(self.source.start, self.capital)
        loop.subscribe(Bar, self.on_bar)
        loop.subscribe(OrderIntent, self.on_intent)
        loop.subscribe(Fill, self.on_fill)
        loop.subscribe(OrderUpdate, self.on_update)
        loop.add_source(self.source)
        loop.run()
        self._mark()
        return BenchmarkResult(
            benchmark=self.benchmark,
            ledger=self.ledger,
            curve=self.curve,
            fills=self.fills,
            log_hash=loop.log_hash(),
            rejections=self.rejections,
            deposited=self.deposited,
            rebalances=self.rebalances,
            same_bar_fills=self.same_bar,
            traded_notional=self.traded,
            intents=self.intents,
        )


def run_benchmark(
    benchmark: Benchmark,
    *,
    source: HistoricalBarSource,
    rules: Mapping[str, SymbolRules],
    costs: CostModel,
    capital: Decimal,
) -> BenchmarkResult:
    """Run one benchmark on ``source`` (which must hold exactly its instruments)."""
    wanted = set(benchmark.weights)
    have = {inst.split(":", 1)[1] for inst in source.instruments}
    if have != wanted:
        raise ValueError(f"{benchmark.value} precisa de {sorted(wanted)}, recebeu {sorted(have)}")
    missing = sorted(s for s in wanted if s not in rules)
    if missing:
        raise ValueError(f"sem regras de negociação para {missing}")
    return _Runner(benchmark, source, rules, costs, capital).run()


def instruments_for(benchmark: Benchmark, exchange: str) -> Sequence[str]:
    return [f"{exchange}:{symbol}" for symbol in benchmark.weights]
