"""Domain event contracts (F2.01): invalid events cannot be built."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from crypto_intel.core.clock import NaiveDatetimeError
from crypto_intel.core.events import (
    Bar,
    Direction,
    Fill,
    OrderIntent,
    OrderSide,
    OrderStatus,
    OrderType,
    RiskCheckResult,
    RiskDecision,
    Signal,
    SleeveId,
    TargetPosition,
)
from crypto_intel.core.market import BarInterval

T = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
H = timedelta(hours=1)


def bar(**over: object) -> Bar:
    fields: dict[str, object] = {
        "event_id": "b1",
        "event_time": T + H,
        "available_time": T + H + timedelta(seconds=2),
        "instrument": "BINANCE:BTCUSDT",
        "interval": BarInterval.H1,
        "open_time": T,
        "open": Decimal("100"),
        "high": Decimal("110"),
        "low": Decimal("95"),
        "close": Decimal("105"),
        "volume": Decimal("3"),
        "quote_volume": Decimal("300"),
        "trades": 10,
    }
    fields.update(over)
    return Bar.model_validate(fields)


def signal(**over: object) -> Signal:
    fields: dict[str, object] = {
        "event_id": "s1",
        "event_time": T,
        "available_time": T,
        "sleeve": SleeveId.MEDIUM,
        "strategy_id": "M1",
        "strategy_version": "0.1",
        "instrument": "BINANCE:BTCUSDT",
        "direction": Direction.LONG,
        "strength": 0.7,
        "confidence": 0.5,
        "horizon": timedelta(days=10),
        "valid_until": T + H,
        "invalidation_price": Decimal("90"),
        "rationale": {"trend": 1.2},
    }
    fields.update(over)
    return Signal.model_validate(fields)


def test_valid_bar_is_immutable() -> None:
    b = bar()
    assert b.close == Decimal("105")
    with pytest.raises(ValidationError):
        b.close = Decimal(1)  # type: ignore[misc]


@pytest.mark.parametrize(
    "over",
    [
        {"high": Decimal("104")},  # close above high
        {"low": Decimal("101")},  # open below low
        {"open": Decimal("0")},
        {"volume": Decimal("-1")},
        {"event_time": T},  # closes when it opens
        {"available_time": T + H - timedelta(seconds=1)},  # known before it happened
        {"extra_field": 1},
    ],
)
def test_invalid_bars_are_rejected(over: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        bar(**over)


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises((ValidationError, NaiveDatetimeError)):
        bar(open_time=datetime(2026, 12, 8, 12, 0))  # noqa: DTZ001


def test_signal_rules() -> None:
    assert signal().direction is Direction.LONG
    for over in (
        {"strength": 1.5},
        {"confidence": -0.1},
        {"valid_until": T},
        {"horizon": timedelta(0)},
        {"invalidation_price": Decimal(0)},
        {"direction": "SHORT"},  # spot only
    ):
        with pytest.raises(ValidationError):
            signal(**over)


def test_target_never_negative() -> None:
    common = {
        "event_id": "t1",
        "event_time": T,
        "available_time": T,
        "sleeve": SleeveId.SHORT,
        "strategy_id": "C1",
        "instrument": "BINANCE:BTCUSDT",
        "signal_id": "s1",
    }
    assert TargetPosition.model_validate({**common, "target_qty": Decimal(0)}).target_qty == 0
    with pytest.raises(ValidationError):
        TargetPosition.model_validate({**common, "target_qty": Decimal("-0.1")})


def test_risk_decision_rules() -> None:
    ok = RiskCheckResult(name="max_per_asset", passed=True)
    bad = RiskCheckResult(name="daily_loss", passed=False, detail="perda diária 2,1% > 2%")
    common = {"event_id": "r1", "event_time": T, "available_time": T, "target_id": "t1"}
    approved = RiskDecision.model_validate(
        {**common, "approved": True, "adjusted_qty": Decimal("0.01"), "checks": (ok,)}
    )
    assert approved.adjusted_qty == Decimal("0.01")
    vetoed = RiskDecision.model_validate({**common, "approved": False, "checks": (ok, bad)})
    assert vetoed.adjusted_qty is None
    for over in (
        {"approved": True},  # no quantity
        {"approved": False, "adjusted_qty": Decimal(1), "checks": (bad,)},
        {"approved": False, "checks": (ok,)},  # veto without a reason
    ):
        with pytest.raises(ValidationError):
            RiskDecision.model_validate({**common, **over})


def test_order_intent_limit_price() -> None:
    common = {
        "event_id": "o1",
        "event_time": T,
        "available_time": T,
        "client_order_id": "medium-M1-abc",
        "sleeve": SleeveId.MEDIUM,
        "instrument": "BINANCE:BTCUSDT",
        "side": OrderSide.BUY,
        "quantity": Decimal("0.01"),
        "risk_decision_id": "r1",
    }
    OrderIntent.model_validate({**common, "order_type": OrderType.MARKET})
    OrderIntent.model_validate(
        {**common, "order_type": OrderType.LIMIT, "limit_price": Decimal("100")}
    )
    with pytest.raises(ValidationError):
        OrderIntent.model_validate({**common, "order_type": OrderType.LIMIT})
    with pytest.raises(ValidationError):
        OrderIntent.model_validate(
            {**common, "order_type": OrderType.MARKET, "limit_price": Decimal("100")}
        )
    with pytest.raises(ValidationError):
        OrderIntent.model_validate({**common, "order_type": OrderType.MARKET, "quantity": 0})


def test_fill_notional_and_final_statuses() -> None:
    fill = Fill(
        event_id="f1",
        event_time=T,
        available_time=T,
        client_order_id="medium-M1-abc",
        trade_id="1",
        sleeve=SleeveId.MEDIUM,
        instrument="BINANCE:BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("0.015"),
        price=Decimal("90000.10"),
        fee=Decimal("0.00001500"),
        fee_asset="BTC",
        is_maker=False,
    )
    assert fill.notional == Decimal("1350.00150")
    assert OrderStatus.FILLED.is_final and not OrderStatus.ACCEPTED.is_final
