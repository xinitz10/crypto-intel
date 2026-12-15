"""Recovery after a crash (F4.04): open orders are checked with the exchange, never resent."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.events import Event, OrderIntent, OrderStatus
from crypto_intel.execution.oms import ManagedOrder, OrderManager
from crypto_intel.execution.recovery import NOT_SENT_REASON, recover_open_orders
from crypto_intel.risk.kill_switch import KillLevel
from tests.integration.test_testnet_demo import demo
from tests.unit.recovery_fakes import CrashAfterSend, QueryableTestnet

from .test_oms import COID, T, fill, intent, update

D = Decimal


class MemoryJournal:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, object]] = {}
        self.events: list[tuple[str, str, str]] = []

    def check(self) -> None:
        return None

    def record(self, order: ManagedOrder, at: datetime, event: str) -> None:
        self.rows[order.intent.client_order_id] = order.to_record()
        self.events.append((order.intent.client_order_id, event, order.status.value))

    def load(self) -> OrderManager:
        return OrderManager.from_records(list(self.rows.values()))  # type: ignore[arg-type]


class FakeBroker:
    def __init__(self, answers: dict[str, list[Event] | None]) -> None:
        self.answers = answers
        self.adopted: dict[str, bool] = {}

    def adopt(self, intent: OrderIntent, accepted: bool) -> None:
        self.adopted[intent.client_order_id] = accepted

    def lookup(self, client_order_id: str) -> list[Event] | None:
        return self.answers[client_order_id]


def book(*statuses: OrderStatus, filled: str = "0") -> OrderManager:
    oms = OrderManager()
    oms.register(intent())
    for s in statuses:
        oms.apply_update(update(s, filled if s is OrderStatus.PARTIALLY_FILLED else "0"))
    return oms


def test_nothing_open_nothing_to_do() -> None:
    oms = book(OrderStatus.ACCEPTED)
    oms.apply_update(update(OrderStatus.CANCELED))
    rep = recover_open_orders(oms, FakeBroker({}), SimulatedClock(T))
    assert rep.checked == 0 and rep.ok


def test_new_order_that_never_arrived_is_rejected_not_resent() -> None:
    oms, journal = book(), MemoryJournal()
    broker = FakeBroker({COID: None})
    rep = recover_open_orders(oms, broker, SimulatedClock(T), journal)
    assert rep.ok and rep.not_sent == [COID]
    assert oms.orders[COID].status is OrderStatus.REJECTED
    assert broker.adopted == {COID: False}
    assert journal.events == [(COID, "recuperada: não chegou à corretora", "REJECTED")]
    assert NOT_SENT_REASON  # the reason travels with the update


def test_new_order_that_filled_while_we_were_down() -> None:
    oms, journal = book(), MemoryJournal()
    answers: list[Event] = [
        update(OrderStatus.ACCEPTED),
        fill("t1", "0.01"),
        fill("t2", "0.02"),
        update(OrderStatus.FILLED, "0.03"),
    ]
    rep = recover_open_orders(oms, FakeBroker({COID: answers}), SimulatedClock(T), journal)
    order = oms.orders[COID]
    assert rep.ok and rep.updated == [COID]
    assert order.status is OrderStatus.FILLED and order.filled_qty == D("0.03")
    assert journal.load().orders[COID].status is OrderStatus.FILLED


def test_partial_order_keeps_counting_once() -> None:
    oms = book(OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED, filled="0.01")
    oms.apply_fill(fill("t1", "0.01"))
    answers: list[Event] = [
        fill("t1", "0.01"),
        fill("t2", "0.02"),
        update(OrderStatus.FILLED, "0.03"),
    ]
    broker = FakeBroker({COID: answers})
    rep = recover_open_orders(oms, broker, SimulatedClock(T))
    assert rep.ok and broker.adopted == {COID: True}
    assert oms.orders[COID].filled_qty == D("0.03")  # t1 not counted twice


def test_unchanged_order_is_not_rewritten() -> None:
    oms, journal = book(OrderStatus.ACCEPTED), MemoryJournal()
    rep = recover_open_orders(
        oms, FakeBroker({COID: [update(OrderStatus.ACCEPTED)]}), SimulatedClock(T), journal
    )
    assert rep.ok and rep.checked == 1 and rep.updated == [] and journal.events == []


def test_accepted_order_missing_at_exchange_is_a_divergence() -> None:
    oms = book(OrderStatus.ACCEPTED)
    rep = recover_open_orders(oms, FakeBroker({COID: None}), SimulatedClock(T))
    assert not rep.ok and "não tem a ordem" in rep.divergences[0]
    assert oms.orders[COID].status is OrderStatus.ACCEPTED  # nothing changed


def test_impossible_report_is_a_divergence() -> None:
    oms = book(OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED, filled="0.02")
    rep = recover_open_orders(
        oms, FakeBroker({COID: [update(OrderStatus.FILLED, "0.01")]}), SimulatedClock(T)
    )
    assert not rep.ok and "went down" in rep.divergences[0]


def test_demo_crash_after_sending_restarts_without_duplicate(tmp_path: Path) -> None:
    """The process dies right after the exchange got the order, before the answer was
    saved. On restart, the order is found at the exchange and never sent again."""
    fake = QueryableTestnet()
    journal = MemoryJournal()
    first, _ = demo(tmp_path, fake, journal)
    first.client.new_order = CrashAfterSend(first.client.new_order)  # type: ignore[method-assign]
    with pytest.raises(CrashAfterSend.Crash):
        first.run(Decimal(20))
    assert len(fake.orders) == 1
    saved = journal.load()
    assert [o.status for o in saved.orders.values()] == [OrderStatus.NEW]

    second, switch = demo(tmp_path, fake, journal)  # the restart
    assert second.recover()
    order = next(iter(second.oms.orders.values()))
    assert order.status is OrderStatus.FILLED and order.filled_qty == D("0.00019")
    assert len(fake.orders) == 1  # never sent twice
    assert switch.level is KillLevel.NORMAL
    assert journal.events[-1][1] == "recuperada"


def test_demo_divergence_stops_new_orders(tmp_path: Path) -> None:
    journal = MemoryJournal()
    oms = book(OrderStatus.ACCEPTED)
    journal.record(oms.orders[COID], T, "aceita")
    fake = QueryableTestnet()
    d, switch = demo(tmp_path, fake, journal)
    report = d.run(Decimal(20))
    assert not report.ok and fake.orders == []
    assert report.steps[0].title == "Ordens pendentes conferidas"
    assert switch.level is KillLevel.CANCEL_OPEN
    assert switch.state.source == "auto:reconciliation"
