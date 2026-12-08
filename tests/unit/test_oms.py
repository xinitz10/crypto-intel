"""Order state machine (F2.07)."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.core.events import (
    Fill,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
    OrderUpdate,
    SleeveId,
)
from crypto_intel.execution.oms import (
    TRANSITIONS,
    OrderManager,
    OrderStateError,
    make_client_order_id,
)

T = datetime(2026, 12, 8, 12, tzinfo=UTC)
D = Decimal
COID = make_client_order_id(SleeveId.MEDIUM, "M1_trend", "risk:42")


def intent(qty: str = "0.03", coid: str = COID) -> OrderIntent:
    return OrderIntent(
        event_id="oi1",
        event_time=T,
        available_time=T,
        client_order_id=coid,
        sleeve=SleeveId.MEDIUM,
        instrument="BINANCE:BTCUSDT",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=D(qty),
        risk_decision_id="risk:42",
    )


def update(status: OrderStatus, filled: str = "0", coid: str = COID) -> OrderUpdate:
    return OrderUpdate(
        event_id=f"u:{status}:{filled}",
        event_time=T,
        available_time=T,
        client_order_id=coid,
        status=status,
        filled_qty=D(filled),
    )


def fill(trade: str, qty: str, price: str = "90000", side: OrderSide = OrderSide.BUY) -> Fill:
    return Fill(
        event_id=f"f{trade}",
        event_time=T,
        available_time=T,
        client_order_id=COID,
        trade_id=trade,
        sleeve=SleeveId.MEDIUM,
        instrument="BINANCE:BTCUSDT",
        side=side,
        quantity=D(qty),
        price=D(price),
        fee=D(0),
        fee_asset="USDT",
        is_maker=False,
    )


def test_client_order_id_is_deterministic_and_safe() -> None:
    again = make_client_order_id(SleeveId.MEDIUM, "M1_trend", "risk:42")
    other = make_client_order_id(SleeveId.MEDIUM, "M1_trend", "risk:43")
    assert COID == again != other
    assert COID.startswith("m-M1trend-")
    assert len(COID) == 32
    assert COID.replace("-", "").isalnum()
    long = make_client_order_id(SleeveId.SHORT, "!!!", "k")
    assert long.startswith("s-x-") and len(long) == 32


def test_full_lifecycle_with_partial_fills() -> None:
    oms = OrderManager()
    order, created = oms.register(intent())
    assert created and order.status is OrderStatus.NEW
    for status, filled in [
        (OrderStatus.SUBMITTED, "0"),
        (OrderStatus.ACCEPTED, "0"),
        (OrderStatus.PARTIALLY_FILLED, "0.01"),
        (OrderStatus.PARTIALLY_FILLED, "0.02"),
        (OrderStatus.FILLED, "0.03"),
    ]:
        oms.apply_update(update(status, filled))
    assert oms.apply_fill(fill("1", "0.01", "90000"))
    assert oms.apply_fill(fill("2", "0.02", "90300"))
    assert not oms.apply_fill(fill("2", "0.02", "90300"))  # same trade twice
    assert order.filled_qty == D("0.03")
    assert order.average_price == D("90200")
    assert order.remaining == 0
    assert order.history == [
        "NEW",
        "SUBMITTED",
        "ACCEPTED",
        "PARTIALLY_FILLED",
        "PARTIALLY_FILLED",
        "FILLED",
    ]
    assert oms.open_orders() == []


def test_idempotent_register() -> None:
    oms = OrderManager()
    first, created = oms.register(intent())
    again, created_again = oms.register(intent())
    assert created and not created_again and first is again
    with pytest.raises(OrderStateError, match="reused"):
        oms.register(intent(qty="0.5"))


@pytest.mark.parametrize(
    ("path", "bad"),
    [
        ([OrderStatus.ACCEPTED, OrderStatus.FILLED], OrderStatus.ACCEPTED),
        ([OrderStatus.REJECTED], OrderStatus.ACCEPTED),
        ([OrderStatus.ACCEPTED, OrderStatus.CANCELED], OrderStatus.PARTIALLY_FILLED),
        ([], OrderStatus.FILLED),  # NEW cannot fill before being accepted
    ],
)
def test_impossible_transitions_fail_closed(path: list[OrderStatus], bad: OrderStatus) -> None:
    oms = OrderManager()
    oms.register(intent())
    for status in path:
        oms.apply_update(update(status))
    with pytest.raises(OrderStateError, match="impossible"):
        oms.apply_update(update(bad))


def test_duplicate_report_and_guards() -> None:
    oms = OrderManager()
    oms.register(intent())
    oms.apply_update(update(OrderStatus.ACCEPTED))
    oms.apply_update(update(OrderStatus.ACCEPTED))  # repeated report: ignored
    oms.apply_update(update(OrderStatus.PARTIALLY_FILLED, "0.02"))
    with pytest.raises(OrderStateError, match="went down"):
        oms.apply_update(update(OrderStatus.PARTIALLY_FILLED, "0.01"))
    with pytest.raises(OrderStateError, match="reported more"):
        oms.apply_update(update(OrderStatus.PARTIALLY_FILLED, "0.5"))
    with pytest.raises(OrderStateError, match="more than ordered"):
        oms.apply_fill(fill("9", "0.04"))
    with pytest.raises(OrderStateError, match="does not match"):
        oms.apply_fill(fill("8", "0.01", side=OrderSide.SELL))
    with pytest.raises(OrderStateError, match="unknown"):
        oms.apply_update(update(OrderStatus.ACCEPTED, coid="nope"))
    assert [o.intent.client_order_id for o in oms.open_orders(SleeveId.MEDIUM)] == [COID]
    assert oms.open_orders(SleeveId.SHORT) == []


def test_final_states_have_no_exit() -> None:
    for status, allowed in TRANSITIONS.items():
        assert (not allowed) == status.is_final


def test_save_and_load_survive_restart(tmp_path: Path) -> None:
    oms = OrderManager()
    oms.register(intent())
    oms.apply_update(update(OrderStatus.ACCEPTED))
    oms.apply_fill(fill("1", "0.01"))
    path = tmp_path / "oms" / "orders.json"
    oms.save(path)
    restored = OrderManager.load(path)
    order = restored.orders[COID]
    assert order.status is OrderStatus.ACCEPTED
    assert order.filled_qty == D("0.01")
    assert not restored.apply_fill(fill("1", "0.01"))  # still remembers the trade
    _, created = restored.register(intent())
    assert not created  # a retry after restart does not create a second order
