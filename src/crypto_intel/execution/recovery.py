"""Recovery after a crash or a reboot (F4.04): check every open order with the exchange
before any new order.

For each order the journal still has as open:

* the exchange has it: apply what happened meanwhile (fills, filled, canceled...);
* the exchange does not have it and we never got an answer (``NEW``): it never arrived.
  It is marked ``REJECTED`` here and **not sent again**: a new decision makes a new order;
* the exchange does not have it but we saw it accepted: a divergence. Nothing is changed
  and the caller must stop new orders (the reconciliation kill-switch trigger);
* an impossible change (e.g. the exchange reports less filled than we counted): also a
  divergence.

Every change is written to the journal with the event ``recuperada``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from crypto_intel.core.clock import Clock
from crypto_intel.core.events import Event, Fill, OrderIntent, OrderStatus, OrderUpdate
from crypto_intel.execution.oms import ManagedOrder, OrderManager, OrderStateError
from crypto_intel.execution.order_journal import OrderJournal

NOT_SENT_REASON = "não chegou à corretora (recuperação); não reenviada"


class RecoverableBroker(Protocol):
    def adopt(self, intent: OrderIntent, accepted: bool) -> None: ...

    def lookup(self, client_order_id: str) -> list[Event] | None: ...


@dataclass
class RecoveryReport:
    checked: int = 0
    updated: list[str] = field(default_factory=list[str])
    not_sent: list[str] = field(default_factory=list[str])
    divergences: list[str] = field(default_factory=list[str])

    @property
    def ok(self) -> bool:
        return not self.divergences


def recover_open_orders(
    oms: OrderManager,
    broker: RecoverableBroker,
    clock: Clock,
    journal: OrderJournal | None = None,
) -> RecoveryReport:
    report = RecoveryReport()
    for order in list(oms.open_orders()):
        report.checked += 1
        coid = order.intent.client_order_id
        accepted = order.status in (OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED)
        broker.adopt(order.intent, accepted)
        events = broker.lookup(coid)
        if events is None:
            if order.status is OrderStatus.NEW:
                now = clock.now()
                oms.apply_update(
                    OrderUpdate(
                        event_id=f"recover:{coid}:not-sent",
                        event_time=now,
                        available_time=now,
                        client_order_id=coid,
                        status=OrderStatus.REJECTED,
                        filled_qty=order.reported_qty,
                        reason=NOT_SENT_REASON,
                    )
                )
                report.not_sent.append(coid)
                _record(journal, order, clock, "recuperada: não chegou à corretora")
            else:
                report.divergences.append(
                    f"{coid}: {order.status.value} aqui, mas a corretora não tem a ordem"
                )
            continue
        before = (order.status, order.filled_qty)
        try:
            for event in events:
                if isinstance(event, OrderUpdate):
                    oms.apply_update(event)
                elif isinstance(event, Fill):
                    oms.apply_fill(event)
        except OrderStateError as exc:
            report.divergences.append(f"{coid}: {exc}")
            continue
        if (order.status, order.filled_qty) != before:
            report.updated.append(coid)
            _record(journal, order, clock, "recuperada")
    return report


def _record(journal: OrderJournal | None, order: ManagedOrder, clock: Clock, event: str) -> None:
    if journal is not None:
        journal.record(order, clock.now(), event)
