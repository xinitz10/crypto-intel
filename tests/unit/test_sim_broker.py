"""Conservative simulated broker (F2.06)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.core.costs import CostModel, FeeSchedule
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
from crypto_intel.core.market import BarInterval
from crypto_intel.core.symbol_rules import parse_exchange_info
from crypto_intel.execution.adapters.sim_broker import SimBroker, ceil_to_step

D = Decimal
H = timedelta(hours=1)
T0 = datetime(2026, 1, 1, tzinfo=UTC)
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "binance_api"
RULES = {
    r.symbol: r
    for r in parse_exchange_info(json.loads((FIXTURE / "exchange_info_btc_pepe.json").read_bytes()))
}
FEES = FeeSchedule(maker=D("0.00075"), taker=D("0.00075"))
# tight, deep BTC book: 0.2 bps spread, 2M USDT within 1%
COSTS = CostModel(FEES, spread_bps={"BTCUSDT": D("0.2")}, depth_1pct={"BTCUSDT": D(2_000_000)})


def bar(hour: int, o: str, h: str, low: str, c: str, volume: str = "100") -> Bar:
    open_time = T0 + hour * H
    return Bar(
        event_id=f"bar:{hour}",
        event_time=open_time + H,
        available_time=open_time + H + timedelta(seconds=2),
        instrument="BINANCE:BTCUSDT",
        interval=BarInterval.H1,
        open_time=open_time,
        open=D(o),
        high=D(h),
        low=D(low),
        close=D(c),
        volume=D(volume),
        quote_volume=D(volume) * D(c),
        trades=10,
    )


def intent(
    known: datetime,
    side: OrderSide = OrderSide.BUY,
    qty: str = "0.01",
    order_type: OrderType = OrderType.MARKET,
    limit: str | None = None,
    coid: str = "medium-test-1",
    instrument: str = "BINANCE:BTCUSDT",
) -> OrderIntent:
    return OrderIntent(
        event_id=f"oi:{coid}",
        event_time=known,
        available_time=known,
        client_order_id=coid,
        sleeve=SleeveId.MEDIUM,
        instrument=instrument,
        side=side,
        order_type=order_type,
        quantity=D(qty),
        limit_price=D(limit) if limit else None,
        risk_decision_id="r1",
    )


def broker_after(*bars: Bar) -> SimBroker:
    broker = SimBroker(COSTS, RULES)
    for b in bars:
        assert broker.on_bar(b) == []
    return broker


def fills(events: list[Event]) -> list[Fill]:
    return [e for e in events if isinstance(e, Fill)]


def test_market_order_fills_on_next_bar_never_on_decision_bar() -> None:
    decision_bar = bar(0, "90000", "90500", "89500", "90200")
    broker = broker_after(decision_bar)
    accepted = broker.submit(intent(decision_bar.available_time))
    assert isinstance(accepted[0], OrderUpdate) and accepted[0].status is OrderStatus.ACCEPTED
    # replaying the decision bar again: it opened before the decision, so no fill
    assert broker.on_bar(decision_bar) == []
    events = broker.on_bar(bar(1, "90300", "90400", "90100", "90250"))
    (fill,) = fills(events)
    # open 90,300 worsened by half spread (0.1 bps) + slippage for 903 USDT
    # (0.2 x sqrt(903 / 2,000,000) x 1% = 0.425 bps): 0.525 bps = 4.74, rounded UP to the tick
    assert fill.price == D("90304.75")
    assert fill.price > D("90300")
    assert fill.quantity == D("0.01")
    assert fill.fee == (D("0.01") * fill.price * D("0.00075")).quantize(D("1e-8"))
    assert fill.available_time == T0 + 2 * H + timedelta(seconds=2)
    assert events[-1].status is OrderStatus.FILLED  # type: ignore[union-attr]
    assert broker.open_orders == []


def test_market_sell_rounds_down() -> None:
    broker = broker_after(bar(0, "90000", "90500", "89500", "90200"))
    broker.submit(intent(T0 + H + timedelta(seconds=2), side=OrderSide.SELL))
    (fill,) = fills(broker.on_bar(bar(1, "90300", "90400", "90100", "90250")))
    assert fill.price == D("90295.25")  # same cost, rounded DOWN


def test_limit_buy_needs_price_to_trade_through() -> None:
    broker = broker_after(bar(0, "90000", "90500", "89500", "90200"))
    broker.submit(
        intent(T0 + H + timedelta(seconds=2), order_type=OrderType.LIMIT, limit="90000.00")
    )
    # touches the limit exactly: in the queue we may not be reached -> no fill
    assert fills(broker.on_bar(bar(1, "90100", "90200", "90000.00", "90100"))) == []
    # trades one tick through: fills at the limit, as maker
    (fill,) = fills(broker.on_bar(bar(2, "90100", "90200", "89999.99", "90050")))
    assert fill.price == D("90000.00")
    assert fill.is_maker


def test_limit_sell_and_cancel() -> None:
    broker = broker_after(bar(0, "90000", "90500", "89500", "90200"))
    known = T0 + H + timedelta(seconds=2)
    broker.submit(
        intent(known, side=OrderSide.SELL, order_type=OrderType.LIMIT, limit="91000.00", coid="a")
    )
    broker.submit(
        intent(known, side=OrderSide.SELL, order_type=OrderType.LIMIT, limit="95000.00", coid="b")
    )
    (fill,) = fills(broker.on_bar(bar(1, "90500", "91000.01", "90400", "90900")))
    assert fill.client_order_id == "a"
    (update,) = broker.cancel("b", T0 + 3 * H)
    assert isinstance(update, OrderUpdate) and update.status is OrderStatus.CANCELED
    assert broker.cancel("b", T0 + 3 * H) == []


def test_participation_cap_splits_the_order() -> None:
    broker = broker_after(bar(0, "90000", "90500", "89500", "90200"))
    broker.submit(intent(T0 + H + timedelta(seconds=2), qty="0.25"))
    # 10% of 1 BTC volume = 0.1 BTC per bar
    first = broker.on_bar(bar(1, "90300", "90400", "90100", "90250", volume="1"))
    assert [f.quantity for f in fills(first)] == [D("0.1")]
    assert first[-1].status is OrderStatus.PARTIALLY_FILLED  # type: ignore[union-attr]
    assert fills(broker.on_bar(bar(2, "90300", "90400", "90100", "90250", volume="0"))) == []
    broker.on_bar(bar(3, "90300", "90400", "90100", "90250", volume="1"))
    last = broker.on_bar(bar(4, "90300", "90400", "90100", "90250", volume="1"))
    assert [f.quantity for f in fills(last)] == [D("0.05")]
    assert last[-1].filled_qty == D("0.25")  # type: ignore[union-attr]
    assert last[-1].status is OrderStatus.FILLED  # type: ignore[union-attr]


def test_rejections_fail_closed() -> None:
    fresh = SimBroker(COSTS, RULES)
    (no_price,) = fresh.submit(intent(T0))
    assert isinstance(no_price, OrderUpdate) and no_price.status is OrderStatus.REJECTED
    assert "referência" in (no_price.reason or "")
    broker = broker_after(bar(0, "90000", "90500", "89500", "90200"))
    known = T0 + H + timedelta(seconds=2)
    cases = {
        "x1": intent(known, qty="0.00001", coid="x1"),  # ~0.90 USDT < 5 USDT minimum
        "x2": intent(known, qty="0.000015", coid="x2"),  # off the lot step (limit order)
        "x3": intent(known, order_type=OrderType.LIMIT, limit="90000.005", coid="x3"),
        "x4": intent(known, instrument="BINANCE:ETHUSDT", coid="x4"),  # no rules loaded
    }
    for coid, order in cases.items():
        (update,) = broker.submit(order)
        assert isinstance(update, OrderUpdate)
        assert update.status is OrderStatus.REJECTED, coid
        assert update.reason
    (dup,) = broker.submit(intent(known, coid="x1"))
    assert "repetido" in (dup.reason or "")  # type: ignore[union-attr]
    assert broker.open_orders == []


def test_helpers_and_validation() -> None:
    assert ceil_to_step(D("1.001"), D("0.01")) == D("1.01")
    assert ceil_to_step(D("1.001"), D(0)) == D("1.001")
    with pytest.raises(ValueError):
        SimBroker(COSTS, RULES, max_participation=D(0))
