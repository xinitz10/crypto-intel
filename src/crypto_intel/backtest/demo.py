"""Smallest end-to-end backtest: buy once, sell at the end (F2.06 demonstration).

Wires the real pieces together: historical bars -> event loop -> order intent ->
SimBroker (fills on a later bar, with costs and exchange filters) -> Ledger.
It is a plumbing check, not a strategy.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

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

SLEEVE = SleeveId.MEDIUM


@dataclass
class DemoTrade:
    side: OrderSide
    decided_at: datetime
    decision_bar_open: datetime
    bar_open: Decimal | None = None
    fills: list[Fill] = field(default_factory=list[Fill])

    @property
    def quantity(self) -> Decimal:
        return sum((f.quantity for f in self.fills), Decimal(0))

    @property
    def average_price(self) -> Decimal | None:
        qty = self.quantity
        return sum((f.notional for f in self.fills), Decimal(0)) / qty if qty else None


@dataclass
class DemoResult:
    ledger: Ledger
    trades: list[DemoTrade]
    bars: int
    log_hash: str
    same_bar_fills: int
    rejections: list[str]


def run_buy_and_hold(
    *,
    source: HistoricalBarSource,
    rules: Mapping[str, SymbolRules],
    costs: CostModel,
    capital: Decimal,
    invest_fraction: Decimal = Decimal("0.98"),
) -> DemoResult:
    clock = SimulatedClock(source.start)
    loop = EventLoop(clock)
    broker = SimBroker(costs, rules)
    ledger = Ledger(SLEEVE)
    ledger.deposit(source.start, "USDT", capital)
    sell_after = source.end - 2 * source.interval.duration
    inst = source.instruments[0]
    symbol_rules = rules[inst.split(":", 1)[1]]
    trades: list[DemoTrade] = []
    rejections: list[str] = []
    state = {"bars": 0, "same_bar": 0}

    def order(bar: Bar, side: OrderSide, qty: Decimal) -> OrderIntent:
        n = len(trades) + 1
        trades.append(DemoTrade(side, bar.available_time, bar.open_time))
        return OrderIntent(
            event_id=f"intent:{n}",
            event_time=bar.available_time,
            available_time=bar.available_time,
            client_order_id=f"{SLEEVE.value}-demo-{n}",
            sleeve=SLEEVE,
            instrument=inst,
            side=side,
            order_type=OrderType.MARKET,
            quantity=qty,
            risk_decision_id=f"demo-approved-{n}",
        )

    def on_bar(event: Event) -> list[Event]:
        if not isinstance(event, Bar):
            return []
        state["bars"] += 1
        out: list[Event] = list(broker.on_bar(event))
        for fill in (e for e in out if isinstance(e, Fill)):
            trade = next(t for t in trades if t.side is fill.side)
            trade.bar_open = trade.bar_open or event.open
        if not trades:
            qty = floor_to_step(ledger.cash * invest_fraction / event.close, symbol_rules.step_size)
            out.append(order(event, OrderSide.BUY, qty))
        elif len(trades) == 1 and event.event_time >= sell_after:
            base = ledger.base_asset(inst)
            qty = floor_to_step(ledger.balance(base), symbol_rules.step_size)
            if qty > 0 and not broker.open_orders:
                out.append(order(event, OrderSide.SELL, qty))
        return out

    def on_intent(event: Event) -> list[Event]:
        if not isinstance(event, OrderIntent):
            return []
        return broker.submit(event)

    def on_fill(event: Event) -> None:
        if not isinstance(event, Fill):
            return
        trade = next(t for t in trades if t.side is event.side)
        if event.event_time <= trade.decided_at:
            state["same_bar"] += 1
        trade.fills.append(event)
        ledger.apply_fill(event)

    def on_update(event: Event) -> None:
        if isinstance(event, OrderUpdate) and event.status is OrderStatus.REJECTED:
            rejections.append(event.reason or "?")

    loop.subscribe(Bar, on_bar)
    loop.subscribe(OrderIntent, on_intent)
    loop.subscribe(Fill, on_fill)
    loop.subscribe(OrderUpdate, on_update)
    loop.add_source(source)
    loop.run()
    return DemoResult(ledger, trades, state["bars"], loop.log_hash(), state["same_bar"], rejections)
