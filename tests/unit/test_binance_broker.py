from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.events import (
    Fill,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
    OrderUpdate,
    SleeveId,
)
from crypto_intel.execution.adapters.binance_broker import BinanceTestnetBroker, UncertainOrderError
from crypto_intel.execution.adapters.binance_testnet import (
    BinanceTestnetClient,
    BinanceTestnetCredentials,
)
from crypto_intel.execution.oms import OrderManager

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
MS = int(NOW.timestamp() * 1000)
CREDS = BinanceTestnetCredentials("key-12345678", "secret")
D = Decimal

Handler = Callable[[httpx.Request], httpx.Response]


def broker(handler: Handler) -> BinanceTestnetBroker:
    clock = SimulatedClock(NOW)
    client = BinanceTestnetClient(
        CREDS, clock, client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    return BinanceTestnetBroker(client, clock)


def intent(order_type: OrderType = OrderType.MARKET, qty: str = "0.00020") -> OrderIntent:
    return OrderIntent(
        event_id="i1",
        event_time=NOW,
        available_time=NOW,
        client_order_id="s-test-abc123",
        sleeve=SleeveId.SHORT,
        instrument="BINANCE:BTCUSDT",
        side=OrderSide.BUY,
        order_type=order_type,
        quantity=D(qty),
        limit_price=D("90000.00") if order_type is OrderType.LIMIT else None,
        risk_decision_id="rd1",
    )


def order_body(status: str, executed: str, **extra: Any) -> dict[str, Any]:
    return {
        "symbol": "BTCUSDT",
        "orderId": 77,
        "clientOrderId": "s-test-abc123",
        "transactTime": MS,
        "executedQty": executed,
        "status": status,
        **extra,
    }


def params(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}


def apply(oms: OrderManager, events: list[Any]) -> None:
    for e in events:
        if isinstance(e, OrderUpdate):
            oms.apply_update(e)
        elif isinstance(e, Fill):
            oms.apply_fill(e)


def test_market_buy_filled_at_once() -> None:
    sent: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/api/v3/order"
        assert request.url.host == "testnet.binance.vision"
        sent.update(params(request))
        fills = [
            {
                "price": "100000.00",
                "qty": "0.00015",
                "commission": "0",
                "commissionAsset": "BNB",
                "tradeId": 1,
            },
            {
                "price": "100010.00",
                "qty": "0.00005",
                "commission": "0",
                "commissionAsset": "BNB",
                "tradeId": 2,
            },
        ]
        return httpx.Response(200, json=order_body("FILLED", "0.00020000", fills=fills))

    events = broker(handler).submit(intent())
    assert sent["type"] == "MARKET" and sent["side"] == "BUY" and sent["quantity"] == "0.0002"
    assert sent["newClientOrderId"] == "s-test-abc123" and "price" not in sent
    assert "signature" in sent
    kinds = [type(e).__name__ for e in events]
    assert kinds == ["OrderUpdate", "Fill", "Fill", "OrderUpdate"]
    oms = OrderManager()
    oms.register(intent())
    apply(oms, events)
    order = oms.orders["s-test-abc123"]
    assert order.status is OrderStatus.FILLED and order.filled_qty == D("0.0002")
    assert order.average_price == D("100002.5")


def test_limit_rests_then_fills_on_refresh() -> None:
    state = {"status": "NEW", "executed": "0"}

    def handler(request: httpx.Request) -> httpx.Response:
        p = params(request)
        if request.method == "POST":
            assert p["timeInForce"] == "GTC" and p["price"] == "90000"
            return httpx.Response(200, json=order_body("NEW", "0", fills=[]))
        if request.url.path == "/api/v3/order":
            assert p["origClientOrderId"] == "s-test-abc123"
            return httpx.Response(
                200, json=order_body(state["status"], state["executed"], updateTime=MS)
            )
        assert request.url.path == "/api/v3/myTrades" and p["orderId"] == "77"
        trade = {
            "id": 9,
            "price": "90000",
            "qty": "0.0002",
            "commission": "0.1",
            "commissionAsset": "USDT",
            "isMaker": True,
            "time": MS,
        }
        return httpx.Response(200, json=[trade])

    b = broker(handler)
    oms = OrderManager()
    oms.register(intent(OrderType.LIMIT))
    first = b.submit(intent(OrderType.LIMIT))
    assert [e.status for e in first if isinstance(e, OrderUpdate)] == [OrderStatus.ACCEPTED]
    apply(oms, first)
    state.update(status="FILLED", executed="0.0002")
    later = b.refresh("s-test-abc123")
    assert [type(e).__name__ for e in later] == ["Fill", "OrderUpdate"]
    apply(oms, later)
    fill = next(e for e in later if isinstance(e, Fill))
    assert fill.is_maker and fill.fee == D("0.1")
    assert oms.orders["s-test-abc123"].status is OrderStatus.FILLED
    assert b.refresh("s-test-abc123")[-1].status is OrderStatus.FILLED  # type: ignore[union-attr]


def test_refused_order_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"code": -2010, "msg": "Account has insufficient balance."})

    events = broker(handler).submit(intent())
    assert len(events) == 1 and isinstance(events[0], OrderUpdate)
    assert events[0].status is OrderStatus.REJECTED and "-2010" in (events[0].reason or "")
    oms = OrderManager()
    oms.register(intent())
    apply(oms, events)


def test_server_error_is_reconciled_by_query() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(503, json={"code": -1000, "msg": "unknown"})
        if request.url.path == "/api/v3/order":
            return httpx.Response(200, json=order_body("FILLED", "0.0002", updateTime=MS))
        trade = {
            "id": 5,
            "price": "100000",
            "qty": "0.0002",
            "commission": "0",
            "commissionAsset": "BNB",
            "time": MS,
        }
        return httpx.Response(200, json=[trade])

    events = broker(handler).submit(intent())
    assert [type(e).__name__ for e in events] == ["OrderUpdate", "Fill", "OrderUpdate"]


def test_unknown_outcome_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(400, json={"code": -2013, "msg": "Order does not exist."})

    with pytest.raises(UncertainOrderError, match="pare e confira"):
        broker(handler).submit(intent())

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(UncertainOrderError, match="sem conexão"):
        broker(offline).submit(intent())

    def weird(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=order_body("SOMETHING_NEW", "0"))

    with pytest.raises(UncertainOrderError, match="não reconhecido"):
        broker(weird).submit(intent())


def test_cancel_partially_filled_and_unknown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json=order_body("NEW", "0"))
        if request.method == "DELETE":
            assert params(request)["origClientOrderId"] == "s-test-abc123"
            return httpx.Response(200, json=order_body("CANCELED", "0.0001"))
        trade = {
            "id": 3,
            "price": "90000",
            "qty": "0.0001",
            "commission": "0",
            "commissionAsset": "BNB",
            "time": MS,
        }
        return httpx.Response(200, json=[trade])

    b = broker(handler)
    oms = OrderManager()
    oms.register(intent(OrderType.LIMIT))
    apply(oms, b.submit(intent(OrderType.LIMIT)))
    events = b.cancel("s-test-abc123", NOW)
    apply(oms, events)
    order = oms.orders["s-test-abc123"]
    assert order.status is OrderStatus.CANCELED and order.filled_qty == D("0.0001")
    assert b.on_bar(None) == []  # type: ignore[arg-type]
    with pytest.raises(UncertainOrderError):
        b.cancel("nope", NOW)
