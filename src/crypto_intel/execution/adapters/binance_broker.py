"""``Broker`` for the Binance **spot testnet** (F4.06): real orders, play money.

It implements the same ``Broker`` port as the SimBroker (ADR-0002), so the risk engine,
the OMS and the kill switch work unchanged. It never decides what to trade.

Status mapping (spot ``Order status`` enum, checked 2026-12-15 at
developers.binance.com/docs/binance-spot-api-docs/enums)::

    NEW -> ACCEPTED, PENDING_NEW -> SUBMITTED, PARTIALLY_FILLED, FILLED, CANCELED,
    REJECTED, EXPIRED and EXPIRED_IN_MATCH (self-trade prevention) -> EXPIRED

Our OMS walks NEW -> ACCEPTED -> FILLED, so an order the exchange filled at once is
reported as ACCEPTED, then the fills, then FILLED.

Failure policy (fail closed):

* the exchange refuses the order (HTTP 4xx with a Binance code) -> ``REJECTED`` with the
  reason; nothing was created;
* no answer, or HTTP 5xx: the outcome is unknown (the order may exist). The broker asks
  the exchange by our ``client_order_id``; if that also fails it raises
  ``UncertainOrderError`` and the engine must stop sending orders until reconciled.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from crypto_intel.core.clock import Clock
from crypto_intel.core.events import (
    Bar,
    Event,
    Fill,
    OrderIntent,
    OrderStatus,
    OrderType,
    OrderUpdate,
)
from crypto_intel.execution.adapters.binance_testnet import BinanceApiError, BinanceTestnetClient
from crypto_intel.execution.reconciler import ExchangeOrder, ExchangeSnapshot

ORDER_NOT_FOUND = -2013  # "Order does not exist."
SERVER_ERROR = 500

STATUS: dict[str, OrderStatus] = {
    "NEW": OrderStatus.ACCEPTED,
    "PENDING_NEW": OrderStatus.SUBMITTED,
    "PARTIALLY_FILLED": OrderStatus.PARTIALLY_FILLED,
    "FILLED": OrderStatus.FILLED,
    "CANCELED": OrderStatus.CANCELED,
    "REJECTED": OrderStatus.REJECTED,
    "EXPIRED": OrderStatus.EXPIRED,
    "EXPIRED_IN_MATCH": OrderStatus.EXPIRED,
}


class UncertainOrderError(RuntimeError):
    """We do not know whether the order exists: stop trading and reconcile."""


def symbol_of(instrument: str) -> str:
    """``BINANCE:BTCUSDT`` -> ``BTCUSDT``."""
    return instrument.split(":", 1)[-1]


def _decimal_text(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text


def _ms(value: Any) -> datetime:
    return datetime.fromtimestamp(int(value) / 1000, tz=UTC)


class BinanceTestnetBroker:
    def __init__(self, client: BinanceTestnetClient, clock: Clock) -> None:
        self._client = client
        self._clock = clock
        self._intents: dict[str, OrderIntent] = {}
        self._seen_trades: set[str] = set()
        self._accepted: set[str] = set()  # orders already reported as ACCEPTED (or later)

    # -- Broker port ---------------------------------------------------------------------

    def submit(self, intent: OrderIntent) -> list[Event]:
        self._intents[intent.client_order_id] = intent
        params = {
            "symbol": symbol_of(intent.instrument),
            "side": intent.side.value,
            "type": intent.order_type.value,
            "quantity": _decimal_text(intent.quantity),
            "newClientOrderId": intent.client_order_id,
            "newOrderRespType": "FULL",
        }
        if intent.order_type is OrderType.LIMIT and intent.limit_price is not None:
            params["timeInForce"] = "GTC"
            params["price"] = _decimal_text(intent.limit_price)
        try:
            body = self._client.new_order(params)
        except BinanceApiError as exc:
            if exc.response.status_code < SERVER_ERROR:
                return [
                    self._update(intent.client_order_id, OrderStatus.REJECTED, Decimal(0), str(exc))
                ]
            return self._reconcile(intent, exc)
        except httpx.TransportError as exc:
            return self._reconcile(intent, exc)
        return self._from_order(intent, body, body.get("fills") or [])

    def cancel(self, client_order_id: str, at: datetime) -> list[Event]:
        intent = self._intents.get(client_order_id)
        if intent is None:
            raise UncertainOrderError(f"ordem desconhecida pelo broker: {client_order_id}")
        body = self._client.cancel_order(symbol_of(intent.instrument), client_order_id)
        return self._from_order(intent, body, self._trades(intent, body))

    def on_bar(self, bar: Bar) -> list[Event]:
        return []  # fills come from the exchange, not from candles

    def refresh(self, client_order_id: str) -> list[Event]:
        """Ask the exchange for the order and its trades (e.g. a LIMIT that filled later)."""
        intent = self._intents[client_order_id]
        return self._query(intent)

    def adopt(self, intent: OrderIntent, accepted: bool) -> None:
        """After a restart: learn an order from the journal so it can be looked up.
        ``accepted`` says the journal already has it as ACCEPTED or later."""
        self._intents[intent.client_order_id] = intent
        if accepted:
            self._accepted.add(intent.client_order_id)

    def lookup(self, client_order_id: str) -> list[Event] | None:
        """The order as the exchange sees it now, or ``None`` if the exchange does not
        have it (it never arrived). Other errors are raised."""
        try:
            return self._query(self._intents[client_order_id])
        except BinanceApiError as exc:
            if exc.code == ORDER_NOT_FOUND:
                return None
            raise

    # -- helpers -------------------------------------------------------------------------

    def _reconcile(self, intent: OrderIntent, cause: Exception) -> list[Event]:
        try:
            return self._query(intent)
        except BinanceApiError as exc:
            if exc.code == ORDER_NOT_FOUND:
                raise UncertainOrderError(
                    f"{intent.client_order_id}: sem resposta ao enviar ({type(cause).__name__})"
                    " e a corretora ainda não mostra a ordem; pare e confira antes de reenviar"
                ) from None
            raise UncertainOrderError(
                f"{intent.client_order_id}: estado desconhecido ({exc})"
            ) from None
        except httpx.TransportError:
            raise UncertainOrderError(
                f"{intent.client_order_id}: sem conexão para conferir a ordem"
            ) from None

    def _query(self, intent: OrderIntent) -> list[Event]:
        body = self._client.query_order(symbol_of(intent.instrument), intent.client_order_id)
        return self._from_order(intent, body, self._trades(intent, body))

    def _trades(self, intent: OrderIntent, body: dict[str, Any]) -> list[dict[str, Any]]:
        if Decimal(str(body.get("executedQty", "0"))) <= 0:
            return []
        return [
            {
                "price": t["price"],
                "qty": t["qty"],
                "commission": t["commission"],
                "commissionAsset": t["commissionAsset"],
                "tradeId": t["id"],
                "isMaker": t.get("isMaker", False),
                "time": t.get("time"),
            }
            for t in self._client.my_trades(symbol_of(intent.instrument), int(body["orderId"]))
        ]

    def _now(self, event_time: datetime) -> datetime:
        return max(self._clock.now(), event_time)

    def _update(
        self,
        coid: str,
        status: OrderStatus,
        filled: Decimal,
        reason: str | None = None,
        event_time: datetime | None = None,
    ) -> OrderUpdate:
        at = event_time or self._clock.now()
        return OrderUpdate(
            event_id=f"upd:{coid}:{status.value}:{filled}",
            event_time=at,
            available_time=self._now(at),
            client_order_id=coid,
            status=status,
            filled_qty=filled,
            reason=reason,
        )

    def _from_order(
        self, intent: OrderIntent, body: dict[str, Any], fills: list[dict[str, Any]]
    ) -> list[Event]:
        coid = intent.client_order_id
        raw_status = str(body.get("status", ""))
        status = STATUS.get(raw_status)
        if status is None:
            raise UncertainOrderError(f"{coid}: estado da corretora não reconhecido: {raw_status}")
        stamp = body.get("transactTime") or body.get("updateTime") or body.get("time")
        at = _ms(stamp) if stamp is not None else self._clock.now()
        executed = Decimal(str(body.get("executedQty", "0")))
        events: list[Event] = []
        late = status not in (OrderStatus.ACCEPTED, OrderStatus.SUBMITTED, OrderStatus.REJECTED)
        if late and coid not in self._accepted:
            events.append(self._update(coid, OrderStatus.ACCEPTED, Decimal(0), event_time=at))
        if status is not OrderStatus.SUBMITTED and status is not OrderStatus.REJECTED:
            self._accepted.add(coid)
        for f in fills:
            trade_id = str(f["tradeId"])
            if trade_id in self._seen_trades:
                continue
            self._seen_trades.add(trade_id)
            fill_at = _ms(f["time"]) if f.get("time") is not None else at
            events.append(
                Fill(
                    event_id=f"fill:{coid}:{trade_id}",
                    event_time=fill_at,
                    available_time=self._now(fill_at),
                    client_order_id=coid,
                    trade_id=trade_id,
                    sleeve=intent.sleeve,
                    instrument=intent.instrument,
                    side=intent.side,
                    quantity=Decimal(str(f["qty"])),
                    price=Decimal(str(f["price"])),
                    fee=Decimal(str(f["commission"])),
                    fee_asset=str(f["commissionAsset"]),
                    is_maker=bool(f.get("isMaker", False)),
                )
            )
        events.append(self._update(coid, status, executed, event_time=at))
        return events


def exchange_snapshot(client: BinanceTestnetClient, instruments: Iterable[str]) -> ExchangeSnapshot:
    """Balances (free + locked) and the open orders of ``instruments``, for reconcile."""
    wanted = frozenset(instruments)
    account = client.account()
    balances: dict[str, Decimal] = {}
    for b in account.get("balances", []):
        total = Decimal(str(b.get("free", "0"))) + Decimal(str(b.get("locked", "0")))
        balances[str(b["asset"])] = total
    orders: list[ExchangeOrder] = []
    for instrument in sorted(wanted):
        for o in client.open_orders(symbol_of(instrument)):
            orders.append(
                ExchangeOrder(
                    client_order_id=str(o["clientOrderId"]),
                    instrument=instrument,
                    executed_qty=Decimal(str(o.get("executedQty", "0"))),
                )
            )
    return ExchangeSnapshot(balances, tuple(orders), wanted)
