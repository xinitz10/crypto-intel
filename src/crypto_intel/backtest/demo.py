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
from crypto_intel.reporting.metrics import EquityPoint, TradeRecord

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
    equity_curve: list[EquityPoint] = field(default_factory=list[EquityPoint])

    def round_trips(self) -> list[TradeRecord]:
        """The buy and the sell as one closed trade (empty if the sell never filled)."""
        if len(self.trades) < 2:
            return []
        buy, sell = self.trades[0], self.trades[1]
        if not buy.fills or not sell.fills or sell.quantity != buy.quantity:
            return []
        return [
            TradeRecord(
                entry_time=buy.fills[0].event_time,
                exit_time=sell.fills[-1].event_time,
                pnl=float(self.ledger.realized_pnl),
                entry_notional=float(sum((f.notional for f in buy.fills), Decimal(0))),
                exit_notional=float(sum((f.notional for f in sell.fills), Decimal(0))),
                costs=float(self.ledger.fees_quote),
            )
        ]


class _EquityRecorder:
    """Equity at the close of each bar, taken once every fill of that bar is booked.

    Fills of a bar are handled after the bar itself (same time, later priority), so
    a bar is marked when the next one arrives, and the last one by ``finish``. The
    deposit happens before the first point, so no point carries a flow.
    """

    def __init__(self, ledger: Ledger, base: str) -> None:
        self.ledger = ledger
        self.base = base
        self.points: list[EquityPoint] = []
        self._pending: Bar | None = None

    def on_bar(self, bar: Bar) -> None:
        self.finish()
        self._pending = bar

    def finish(self) -> None:
        bar = self._pending
        if bar is None:
            return
        equity = self.ledger.equity({self.base: bar.close})
        invested = self.ledger.balance(self.base) > 0
        self.points.append(EquityPoint(bar.event_time, float(equity), invested=invested))
        self._pending = None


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
    curve = _EquityRecorder(ledger, ledger.base_asset(inst))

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
        curve.on_bar(event)
        out: list[Event] = list(broker.on_bar(event))
        for fill in (e for e in out if isinstance(e, Fill)):
            trade = next(t for t in trades if t.side is fill.side)
            trade.bar_open = trade.bar_open or event.open
        if not trades:
            qty = floor_to_step(ledger.cash * invest_fraction / event.close, symbol_rules.step_size)
            out.append(order(event, OrderSide.BUY, qty))
        elif len(trades) == 1 and event.event_time >= sell_after:
            qty = floor_to_step(ledger.balance(curve.base), symbol_rules.step_size)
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
    curve.finish()
    return DemoResult(
        ledger, trades, state["bars"], loop.log_hash(), state["same_bar"], rejections, curve.points
    )
