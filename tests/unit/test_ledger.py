"""Per-sleeve ledger (F2.04): hand-checked scenarios and accounting invariants."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from crypto_intel.core.events import Fill, OrderSide, SleeveId
from crypto_intel.core.ledger import InsufficientBalanceError, Ledger, LedgerError

T = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
D = Decimal
_counter = [0]


def fill(
    side: OrderSide,
    qty: str | Decimal,
    price: str | Decimal,
    fee: str | Decimal = "0",
    fee_asset: str = "USDT",
    instrument: str = "BINANCE:BTCUSDT",
    sleeve: SleeveId = SleeveId.MEDIUM,
    trade_id: str | None = None,
) -> Fill:
    _counter[0] += 1
    _n = _counter[0]
    return Fill(
        event_id=f"f{_n}",
        event_time=T + timedelta(minutes=_n),
        available_time=T + timedelta(minutes=_n),
        client_order_id=f"o{_n}",
        trade_id=trade_id or str(_n),
        sleeve=sleeve,
        instrument=instrument,
        side=side,
        quantity=D(qty),
        price=D(price),
        fee=D(fee),
        fee_asset=fee_asset,
        is_maker=False,
    )


def funded(amount: str = "1000") -> Ledger:
    ledger = Ledger(SleeveId.MEDIUM)
    ledger.deposit(T, "USDT", D(amount))
    return ledger


def test_round_trip_to_the_cent() -> None:
    ledger = funded()
    ledger.apply_fill(fill(OrderSide.BUY, "0.01", "50000", fee="0.50"))
    assert ledger.cash == D("499.50")
    assert ledger.lots["BTC"].average_cost == D("50050")  # (500 + 0.50) / 0.01
    ledger.apply_fill(fill(OrderSide.SELL, "0.01", "55000", fee="0.55"))
    assert ledger.cash == D("1048.95")
    assert ledger.realized_pnl == D("48.95")  # 550 - 0.55 - 500.50
    assert ledger.fees_quote == D("1.05")
    assert ledger.lots["BTC"].quantity == 0
    assert ledger.lots["BTC"].cost == 0
    assert ledger.equity({}) - ledger.net_deposits == ledger.realized_pnl
    assert ledger.reconcile() == {}


def test_sell_fee_can_come_from_the_proceeds() -> None:
    ledger = funded("500")
    ledger.apply_fill(fill(OrderSide.BUY, "0.01", "50000"))
    assert ledger.cash == 0
    ledger.apply_fill(fill(OrderSide.SELL, "0.01", "50000", fee="0.50"))
    assert ledger.cash == D("499.50")
    assert ledger.realized_pnl == D("-0.50")


def test_average_cost_over_partial_sells() -> None:
    ledger = funded("10000")
    ledger.apply_fill(fill(OrderSide.BUY, "1", "100"))
    ledger.apply_fill(fill(OrderSide.BUY, "1", "200"))
    assert ledger.lots["BTC"].average_cost == D("150")
    ledger.apply_fill(fill(OrderSide.SELL, "0.5", "300"))
    assert ledger.realized_pnl == D("75")  # 0.5 * (300 - 150)
    assert ledger.lots["BTC"].average_cost == D("150")  # selling never changes it
    assert ledger.unrealized_pnl({"BTC": D("160")}) == D("15")  # 1.5 * 10


def test_fee_paid_in_base_asset() -> None:
    ledger = funded()
    # Binance takes the buy fee from the coin received: 0.1% of 0.01 BTC
    ledger.apply_fill(fill(OrderSide.BUY, "0.01", "50000", fee="0.00001", fee_asset="BTC"))
    assert ledger.balance("BTC") == D("0.00999")
    assert ledger.lots["BTC"].cost == D("500")  # same money, fewer coins
    assert ledger.fees_quote == D("0.50")
    ledger.apply_fill(fill(OrderSide.SELL, "0.00998", "50000", fee="0.00001", fee_asset="BTC"))
    assert ledger.balance("BTC") == 0
    assert ledger.cash == D("999.00")
    assert ledger.realized_pnl == D("-1.00")
    assert ledger.equity({}) - ledger.net_deposits == ledger.realized_pnl


def test_fee_paid_in_bnb() -> None:
    ledger = funded()
    ledger.deposit(T, "BNB", D("0.1"), price=D("600"))  # 60 USDT of BNB, only for fees
    assert ledger.net_deposits == D("1060")
    ledger.apply_fill(
        fill(OrderSide.BUY, "0.01", "50000", fee="0.000625", fee_asset="BNB"),
        fee_asset_price=D("600"),
    )  # 0.075% of 500 = 0.375 USDT = 0.000625 BNB
    assert ledger.balance("BNB") == D("0.099375")
    assert ledger.lots["BTC"].cost == D("500.375")
    assert ledger.fees_quote == D("0.375")
    prices = {"BTC": D("50000"), "BNB": D("600")}
    assert ledger.equity(prices) == D("1059.625")
    assert ledger.equity(prices) - ledger.net_deposits == ledger.realized_pnl + (
        ledger.unrealized_pnl(prices)
    )
    with pytest.raises(LedgerError, match="price of BNB"):
        ledger.apply_fill(fill(OrderSide.SELL, "0.01", "50000", fee="0.0006", fee_asset="BNB"))


def test_overdraw_is_rejected_and_changes_nothing() -> None:
    ledger = funded("100")
    before = (dict(ledger.balances), len(ledger.journal))
    with pytest.raises(InsufficientBalanceError):
        ledger.apply_fill(fill(OrderSide.BUY, "0.01", "50000"))
    with pytest.raises(InsufficientBalanceError):
        ledger.apply_fill(fill(OrderSide.SELL, "0.01", "50000"))
    with pytest.raises(InsufficientBalanceError):
        ledger.withdraw(T, D("100.01"))
    assert (dict(ledger.balances), len(ledger.journal)) == before


def test_duplicates_and_wrong_inputs() -> None:
    ledger = funded()
    f = fill(OrderSide.BUY, "0.001", "50000", trade_id="77")
    assert ledger.apply_fill(f) is True
    assert ledger.apply_fill(f) is False  # replaying the same trade changes nothing
    assert ledger.cash == D("950")
    with pytest.raises(LedgerError, match="sleeve"):
        ledger.apply_fill(fill(OrderSide.BUY, "0.001", "1", sleeve=SleeveId.SHORT))
    with pytest.raises(LedgerError, match="quoted"):
        ledger.apply_fill(fill(OrderSide.BUY, "1", "1", instrument="BINANCE:ETHBTC"))
    with pytest.raises(LedgerError):
        ledger.deposit(T, "USDT", D(0))
    with pytest.raises(LedgerError):
        ledger.deposit(T, "ETH", D(1))  # no price
    with pytest.raises(LedgerError):
        ledger.withdraw(T, D(-1))
    with pytest.raises(LedgerError, match="price of BTC"):
        ledger.equity({})
    ledger.withdraw(T, D("50"))
    assert ledger.net_deposits == D("950")


def test_reconcile_detects_tampering() -> None:
    ledger = funded()
    ledger.balances["USDT"] += D("0.01")
    ledger.balances["ETH"] = D(1)
    assert ledger.reconcile() == {"USDT": D("0.01"), "ETH": D(1)}


prices_st = st.decimals(min_value=D("0.01"), max_value=D("100000"), places=2)
trade_st = st.tuples(
    st.sampled_from([OrderSide.BUY, OrderSide.SELL]),
    st.integers(min_value=1, max_value=100),  # % of what is available
    prices_st,
    st.sampled_from(["USDT", "BTC", "BNB"]),
)


@settings(max_examples=150, deadline=None)
@given(st.lists(trade_st, max_size=25), prices_st, prices_st)
def test_value_is_conserved(
    trades: list[tuple[OrderSide, int, Decimal, str]], btc_now: Decimal, bnb_now: Decimal
) -> None:
    """Whatever the trades: equity - deposits == realized + unrealized, to the last digit.

    Random sequences can compound the balance to ~10^16 USDT, where the default 28 digits
    of ``Decimal`` round the two sides differently; 60 digits keep the check exact.
    """
    with localcontext() as ctx:
        ctx.prec = 60
        _check_conservation(trades, btc_now, bnb_now)


def _check_conservation(
    trades: list[tuple[OrderSide, int, Decimal, str]], btc_now: Decimal, bnb_now: Decimal
) -> None:
    ledger = funded("10000")
    ledger.deposit(T, "BNB", D("5"), price=D("500"))
    bnb_price = D("500")
    for side, pct, price, fee_asset in trades:
        if side is OrderSide.BUY:
            qty = (ledger.cash * pct / 100 / price).quantize(D("0.00001"), rounding="ROUND_DOWN")
        else:
            qty = (ledger.balance("BTC") * pct / 100).quantize(D("0.00001"), rounding="ROUND_DOWN")
        if qty <= 0:
            continue
        fee = (qty * price * D("0.001")).quantize(D("0.00000001"))
        if fee_asset == "BTC":
            fee = (qty * D("0.001")).quantize(D("0.00000001"))
            if side is OrderSide.SELL and ledger.balance("BTC") < qty + fee:
                continue
        elif fee_asset == "BNB":
            fee = (fee / bnb_price).quantize(D("0.00000001"))
        try:
            ledger.apply_fill(fill(side, qty, price, fee=fee, fee_asset=fee_asset), bnb_price)
        except InsufficientBalanceError:
            continue
    prices = {"BTC": btc_now, "BNB": bnb_now}
    assert all(v >= 0 for v in ledger.balances.values())
    assert ledger.reconcile() == {}
    total = ledger.equity(prices) - ledger.net_deposits
    assert total == ledger.realized_pnl + ledger.unrealized_pnl(prices)
