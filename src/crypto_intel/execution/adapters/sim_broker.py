"""Conservative simulated broker for backtests (F2.06).

Rules (ARCHITECTURE §4.7, SPEC §10):

* **never on the decision bar**: an order is only matched against bars still open when
  the order was known (``bar close > intent.available_time``). The bar whose close
  produced the decision has already closed by then, so it never fills the order;
* **market orders** fill at the bar's open, worsened by half the spread and the
  size-dependent slippage of the ``CostModel``, rounded to the tick against us; taker fee;
* **limit orders** wait in the book and fill at the limit price only when the bar trades
  *through* it by at least one tick (being first in the queue is never assumed);
  maker fee;
* **participation cap**: at most ``max_participation`` of the bar's volume per bar; the
  rest waits for the next bars (partial fills);
* **exchange filters** (tick, lot, minimum value) are checked on submit with the real
  rules from exchangeInfo; a symbol without rules or without a reference price is
  rejected (fail closed).

Fills are dated at the bar's close and known at its ``available_time``: the cash from a
fill can only be reused after the bar that produced it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, Decimal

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
)
from crypto_intel.core.symbol_rules import SymbolRules, floor_to_step, order_violations

ZERO = Decimal(0)


def _symbol(instrument: str) -> str:
    return instrument.split(":", 1)[-1]


def ceil_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step == ZERO:
        return value
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


@dataclass
class _Order:
    intent: OrderIntent
    remaining: Decimal
    filled: Decimal = ZERO
    fills: int = 0


class SimBroker:
    def __init__(
        self,
        costs: CostModel,
        rules: Mapping[str, SymbolRules],
        *,
        max_participation: Decimal = Decimal("0.1"),
        fee_asset: str = "USDT",
    ) -> None:
        if not ZERO < max_participation <= 1:
            raise ValueError("max_participation must be in (0, 1]")
        self.costs = costs
        self.rules = rules
        self.max_participation = max_participation
        self.fee_asset = fee_asset
        self._open: dict[str, _Order] = {}
        self._seen: set[str] = set()
        self._last_close: dict[str, Decimal] = {}

    # -- Broker port ------------------------------------------------------------------

    def submit(self, intent: OrderIntent) -> list[Event]:
        reason = self._rejection(intent)
        self._seen.add(intent.client_order_id)
        if reason:
            return [self._update(intent, OrderStatus.REJECTED, ZERO, intent.available_time, reason)]
        self._open[intent.client_order_id] = _Order(intent, intent.quantity)
        return [self._update(intent, OrderStatus.ACCEPTED, ZERO, intent.available_time)]

    def cancel(self, client_order_id: str, at: datetime) -> list[Event]:
        order = self._open.pop(client_order_id, None)
        if order is None:
            return []
        return [self._update(order.intent, OrderStatus.CANCELED, order.filled, at)]

    def on_bar(self, bar: Bar) -> list[Event]:
        events: list[Event] = []
        for coid, order in list(self._open.items()):
            intent = order.intent
            if intent.instrument != bar.instrument or bar.event_time <= intent.available_time:
                continue
            fill = self._match(order, bar)
            if fill is None:
                continue
            order.remaining -= fill.quantity
            order.filled += fill.quantity
            done = order.remaining == ZERO
            status = OrderStatus.FILLED if done else OrderStatus.PARTIALLY_FILLED
            events += [fill, self._update(intent, status, order.filled, bar.available_time)]
            if done:
                del self._open[coid]
        self._last_close[bar.instrument] = bar.close
        return events

    @property
    def open_orders(self) -> list[OrderIntent]:
        return [o.intent for o in self._open.values()]

    # -- matching ---------------------------------------------------------------------

    def _match(self, order: _Order, bar: Bar) -> Fill | None:
        intent = order.intent
        rules = self.rules[_symbol(intent.instrument)]
        tick = rules.tick_size
        buy = intent.side is OrderSide.BUY
        if intent.order_type is OrderType.LIMIT:
            limit = intent.limit_price or ZERO
            crossed = bar.low <= limit - tick if buy else bar.high >= limit + tick
            if not crossed:
                return None
            price, maker = limit, True
        else:
            notional = order.remaining * bar.open
            est = self.costs.estimate(_symbol(intent.instrument), notional)
            rate = (est.half_spread + est.slippage) / notional
            if buy:
                price = ceil_to_step(bar.open * (1 + rate), tick)
            else:
                price = floor_to_step(bar.open * (1 - rate), tick)
            maker = False
        step = rules.step_size if maker else (rules.market_step_size or rules.step_size)
        cap = floor_to_step(bar.volume * self.max_participation, step)
        qty = min(order.remaining, cap)
        if qty <= ZERO or price <= ZERO:
            return None
        rate_fee = self.costs.fees.maker if maker else self.costs.fees.taker
        order.fills += 1
        return Fill(
            event_id=f"fill:{intent.client_order_id}:{order.fills}",
            event_time=bar.event_time,
            available_time=bar.available_time,
            correlation_id=intent.correlation_id,
            causation_id=intent.event_id,
            client_order_id=intent.client_order_id,
            trade_id=f"{intent.client_order_id}-{order.fills}",
            sleeve=intent.sleeve,
            instrument=intent.instrument,
            side=intent.side,
            quantity=qty,
            price=price,
            fee=(qty * price * rate_fee).quantize(Decimal("1e-8")),
            fee_asset=self.fee_asset,
            is_maker=maker,
        )

    def _rejection(self, intent: OrderIntent) -> str | None:
        if intent.client_order_id in self._seen:
            return "client_order_id repetido"
        rules = self.rules.get(_symbol(intent.instrument))
        if rules is None:
            return f"sem regras do par {intent.instrument}"
        market = intent.order_type is OrderType.MARKET
        reference = intent.limit_price if not market else self._last_close.get(intent.instrument)
        if reference is None:
            return "sem preço de referência (nenhum candle visto ainda)"
        problems = order_violations(rules, reference, intent.quantity, market=market)
        return "; ".join(problems) or None

    def _update(
        self,
        intent: OrderIntent,
        status: OrderStatus,
        filled: Decimal,
        at: datetime,
        reason: str | None = None,
    ) -> OrderUpdate:
        return OrderUpdate(
            event_id=f"upd:{intent.client_order_id}:{status.value}:{filled}",
            event_time=at,
            available_time=at,
            correlation_id=intent.correlation_id,
            causation_id=intent.event_id,
            client_order_id=intent.client_order_id,
            status=status,
            filled_qty=filled,
            reason=reason,
        )
