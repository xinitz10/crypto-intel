"""Order management (F2.07): one state machine for backtest, paper and live.

States (ARCHITECTURE §4.7)::

    NEW -> SUBMITTED -> ACCEPTED -> PARTIALLY_FILLED -> FILLED
                 \\          \\             \\-> CANCELED | EXPIRED
                  \\          \\-> CANCELED | REJECTED | EXPIRED
                   \\-> REJECTED | ACCEPTED (a broker may skip SUBMITTED)

Rules:

* ``client_order_id`` is deterministic: the same intent always gets the same id, so a
  retry after a crash can never create a second order (idempotency);
* an impossible transition (e.g. FILLED -> ACCEPTED) raises: something is wrong
  with the broker or our state, and the engine must stop trading (fail closed);
* fills are counted once per trade id and can never exceed the order quantity;
* the whole book of orders can be saved and loaded (JSON file, or the Postgres journal in
  ``execution/order_journal.py``) to survive a restart.

The id uses only letters, digits and ``-`` and at most 32 characters: a conservative
subset. Binance's exact rule for ``newClientOrderId`` is not stated on the order
endpoint page (checked 2026-12-08); it will be confirmed on the testnet (Fase 4).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from crypto_intel.core.events import Fill, OrderIntent, OrderStatus, OrderUpdate, SleeveId

ZERO = Decimal(0)
MAX_ID = 32
_SAFE = re.compile(r"[^A-Za-z0-9]")

S = OrderStatus
TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    S.NEW: frozenset({S.SUBMITTED, S.ACCEPTED, S.REJECTED}),
    S.SUBMITTED: frozenset({S.ACCEPTED, S.REJECTED, S.CANCELED, S.EXPIRED}),
    S.ACCEPTED: frozenset({S.PARTIALLY_FILLED, S.FILLED, S.CANCELED, S.EXPIRED}),
    S.PARTIALLY_FILLED: frozenset({S.PARTIALLY_FILLED, S.FILLED, S.CANCELED, S.EXPIRED}),
    S.FILLED: frozenset(),
    S.CANCELED: frozenset(),
    S.REJECTED: frozenset(),
    S.EXPIRED: frozenset(),
}


class OrderStateError(RuntimeError):
    """Impossible order state: stop sending orders and reconcile."""


def make_client_order_id(sleeve: SleeveId, strategy_id: str, key: str) -> str:
    """``{sleeve}-{strategy}-{hash}``: same inputs, same id. ``key`` identifies the
    decision (e.g. the risk decision id), never a timestamp of the retry."""
    strategy = _SAFE.sub("", strategy_id)[:8] or "x"
    digest = hashlib.sha256(f"{sleeve.value}|{strategy_id}|{key}".encode()).hexdigest()
    prefix = f"{sleeve.value[0]}-{strategy}-"
    return prefix + digest[: MAX_ID - len(prefix)]


@dataclass
class ManagedOrder:
    intent: OrderIntent
    status: OrderStatus = OrderStatus.NEW
    filled_qty: Decimal = ZERO
    filled_notional: Decimal = ZERO
    reported_qty: Decimal = ZERO  # filled quantity as last reported by the broker
    trade_ids: set[str] = field(default_factory=set[str])
    history: list[str] = field(default_factory=list[str])

    @property
    def remaining(self) -> Decimal:
        return self.intent.quantity - self.filled_qty

    @property
    def average_price(self) -> Decimal | None:
        return self.filled_notional / self.filled_qty if self.filled_qty else None

    @property
    def is_open(self) -> bool:
        return not self.status.is_final

    def to_record(self) -> dict[str, Any]:
        """Plain JSON-safe dict (Decimals as strings): the file and the database use it."""
        return {
            "intent": self.intent.model_dump(mode="json"),
            "status": self.status.value,
            "filled_qty": str(self.filled_qty),
            "filled_notional": str(self.filled_notional),
            "reported_qty": str(self.reported_qty),
            "trade_ids": sorted(self.trade_ids),
            "history": self.history,
        }

    @classmethod
    def from_record(cls, r: dict[str, Any]) -> ManagedOrder:
        return cls(
            OrderIntent.model_validate(r["intent"]),
            OrderStatus(r["status"]),
            Decimal(r["filled_qty"]),
            Decimal(r["filled_notional"]),
            Decimal(r["reported_qty"]),
            set(r["trade_ids"]),
            list(r["history"]),
        )


class OrderManager:
    def __init__(self) -> None:
        self.orders: dict[str, ManagedOrder] = {}

    def register(self, intent: OrderIntent) -> tuple[ManagedOrder, bool]:
        """Track a new intent. Returns (order, created); an already known id is not
        created again: the caller must not send it a second time."""
        existing = self.orders.get(intent.client_order_id)
        if existing is not None:
            if existing.intent.model_dump() != intent.model_dump():
                raise OrderStateError(f"{intent.client_order_id} reused for a different order")
            return existing, False
        order = ManagedOrder(intent, history=[OrderStatus.NEW.value])
        self.orders[intent.client_order_id] = order
        return order, True

    def apply_update(self, update: OrderUpdate) -> ManagedOrder:
        order = self._get(update.client_order_id)
        new = update.status
        same_partial = new is order.status is OrderStatus.PARTIALLY_FILLED
        if new is order.status and not same_partial:
            return order  # duplicate report of the current state: nothing changes
        if new not in TRANSITIONS[order.status]:
            raise OrderStateError(
                f"{update.client_order_id}: {order.status.value} -> {new.value} is impossible"
            )
        if update.filled_qty < order.reported_qty:
            raise OrderStateError(f"{update.client_order_id}: filled quantity went down")
        if update.filled_qty > order.intent.quantity:
            raise OrderStateError(f"{update.client_order_id}: reported more than ordered")
        order.reported_qty = update.filled_qty
        order.status = new
        order.history.append(new.value)
        return order

    def apply_fill(self, fill: Fill) -> bool:
        """Count a fill once. Returns False for a trade already counted."""
        order = self._get(fill.client_order_id)
        if fill.trade_id in order.trade_ids:
            return False
        if order.filled_qty + fill.quantity > order.intent.quantity:
            raise OrderStateError(f"{fill.client_order_id}: filled more than ordered")
        if fill.side is not order.intent.side or fill.instrument != order.intent.instrument:
            raise OrderStateError(f"{fill.client_order_id}: fill does not match the order")
        order.trade_ids.add(fill.trade_id)
        order.filled_qty += fill.quantity
        order.filled_notional += fill.notional
        return True

    def open_orders(self, sleeve: SleeveId | None = None) -> list[ManagedOrder]:
        return [
            o
            for o in self.orders.values()
            if o.is_open and (sleeve is None or o.intent.sleeve is sleeve)
        ]

    # -- persistence -----------------------------------------------------------------

    def to_json(self) -> str:
        records = [o.to_record() for o in self.orders.values()]
        return json.dumps(records, ensure_ascii=False, indent=1)

    @classmethod
    def from_json(cls, text: str) -> OrderManager:
        return cls.from_records(json.loads(text))

    @classmethod
    def from_records(cls, records: list[dict[str, Any]]) -> OrderManager:
        manager = cls()
        for r in records:
            order = ManagedOrder.from_record(r)
            manager.orders[order.intent.client_order_id] = order
        return manager

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(self.to_json(), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> OrderManager:
        return cls.from_json(path.read_text(encoding="utf-8"))

    def _get(self, client_order_id: str) -> ManagedOrder:
        order = self.orders.get(client_order_id)
        if order is None:
            raise OrderStateError(f"unknown order {client_order_id}")
        return order
