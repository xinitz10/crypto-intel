"""Reconciliation with the exchange (F4.07)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.events import OrderStatus
from crypto_intel.execution.adapters.binance_broker import exchange_snapshot
from crypto_intel.execution.adapters.binance_testnet import (
    BinanceTestnetClient,
    BinanceTestnetCredentials,
)
from crypto_intel.execution.oms import OrderManager
from crypto_intel.execution.reconciler import (
    ExchangeOrder,
    ExchangeSnapshot,
    is_robot_order,
    reconcile,
)
from crypto_intel.interfaces import cli
from crypto_intel.risk.kill_switch import KillLevel
from tests.integration.test_testnet_demo import FakeTestnet, demo
from tests.unit.test_oms import COID, T, intent, update

D = Decimal
BTC = "BINANCE:BTCUSDT"
OTHER_ROBOT_ID = "s-C1break-0123456789abcdef0123"


def snap(
    orders: tuple[ExchangeOrder, ...] = (), balances: dict[str, Decimal] | None = None
) -> ExchangeSnapshot:
    return ExchangeSnapshot(balances or {}, orders, frozenset({BTC}))


def open_book(filled: str = "0") -> OrderManager:
    oms = OrderManager()
    oms.register(intent())
    oms.apply_update(update(OrderStatus.ACCEPTED))
    if filled != "0":
        oms.apply_update(update(OrderStatus.PARTIALLY_FILLED, filled))
    return oms


def test_robot_ids() -> None:
    assert is_robot_order(COID) and is_robot_order(OTHER_ROBOT_ID)
    assert not is_robot_order("web_123abc") and not is_robot_order("and-9f")


def test_everything_matches() -> None:
    oms = open_book("0.01")
    theirs = (ExchangeOrder(COID, BTC, D("0.01")), ExchangeOrder("web_1", BTC, D(0)))
    assert reconcile(oms, {"BTC": D("0.01")}, snap(theirs, {"BTC": D("0.5")})) == []


def test_open_here_missing_there() -> None:
    diffs = reconcile(open_book(), {}, snap())
    assert len(diffs) == 1 and "ausente lá" in diffs[0]


def test_executed_quantity_differs() -> None:
    diffs = reconcile(open_book("0.01"), {}, snap((ExchangeOrder(COID, BTC, D("0.02")),)))
    assert "executado 0.01 aqui, 0.02 na corretora" in diffs[0]


def test_unknown_robot_order_at_exchange() -> None:
    diffs = reconcile(OrderManager(), {}, snap((ExchangeOrder(OTHER_ROBOT_ID, BTC, D(0)),)))
    assert "desconhecida aqui" in diffs[0]


def test_closed_here_open_there() -> None:
    oms = open_book()
    oms.apply_update(update(OrderStatus.CANCELED))
    diffs = reconcile(oms, {}, snap((ExchangeOrder(COID, BTC, D(0)),)))
    assert "fechada aqui" in diffs[0]


def test_personal_orders_are_ignored() -> None:
    assert reconcile(OrderManager(), {}, snap((ExchangeOrder("web_99", BTC, D(1)),))) == []


def test_instrument_not_fetched_is_a_difference() -> None:
    oms = open_book()
    empty = ExchangeSnapshot({}, (), frozenset())
    assert "não foram consultadas" in reconcile(oms, {}, empty)[0]


@pytest.mark.parametrize(
    ("held", "tol", "ok"),
    [(D("0.5"), D(0), True), (D("0.01"), D(0), True), (D("0.0099"), D(0), False)],
)
def test_balance_must_cover_the_robot(held: Decimal, tol: Decimal, ok: bool) -> None:
    diffs = reconcile(
        OrderManager(), {"BTC": D("0.01"), "USDT": D(0)}, snap(balances={"BTC": held})
    )
    assert (diffs == []) is ok


def test_balance_tolerance_absorbs_dust() -> None:
    expected = {"BTC": D("0.01")}
    held = snap(balances={"BTC": D("0.00999999")})
    assert reconcile(OrderManager(), expected, held)
    assert reconcile(OrderManager(), expected, held, {"BTC": D("0.00000001")}) == []


def test_snapshot_from_testnet() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/account":
            bal = [
                {"asset": "BTC", "free": "0.5", "locked": "0.1"},
                {"asset": "USDT", "free": "10", "locked": "0"},
            ]
            return httpx.Response(200, json={"balances": bal})
        assert request.url.path == "/api/v3/openOrders"
        assert "symbol=BTCUSDT" in str(request.url)
        return httpx.Response(200, json=[{"clientOrderId": COID, "executedQty": "0.01"}])

    client = BinanceTestnetClient(
        BinanceTestnetCredentials("key-12345678", "s"),
        SimulatedClock(T),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    s = exchange_snapshot(client, [BTC])
    assert s.balances == {"BTC": D("0.6"), "USDT": D(10)}
    assert s.open_orders == (ExchangeOrder(COID, BTC, D("0.01")),)
    assert s.instruments == frozenset({BTC})


def test_demo_stops_on_unknown_robot_order(tmp_path: Path) -> None:
    fake = FakeTestnet()
    fake.open_orders = [{"clientOrderId": OTHER_ROBOT_ID, "executedQty": "0"}]
    d, switch = demo(tmp_path, fake)
    report = d.run(D(20))
    assert not report.ok and fake.orders == []
    assert report.steps[-1].title == "Conferência com a corretora"
    assert switch.level is KillLevel.CANCEL_OPEN


def _cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeTestnet) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "key-12345678")
    monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", "s")
    for name in ("POSTGRES_USER", "POSTGRES_DB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path / "data"))
    real_init = BinanceTestnetClient.__init__

    def fake_init(
        self: BinanceTestnetClient, credentials: BinanceTestnetCredentials, clock: object
    ) -> None:
        real_init(
            self,
            credentials,
            SimulatedClock(T),
            client=httpx.Client(transport=httpx.MockTransport(fake)),
        )

    monkeypatch.setattr(BinanceTestnetClient, "__init__", fake_init)


def test_cli_conferir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTestnet()
    _cli_env(tmp_path, monkeypatch, fake)
    ok = CliRunner().invoke(cli.app, ["testnet", "conferir"])
    assert ok.exit_code == 0, ok.output
    assert "tudo bate" in ok.output and "banco de dados não configurado" in ok.output.lower()
    fake.open_orders = [{"clientOrderId": OTHER_ROBOT_ID, "executedQty": "0"}]
    bad = CliRunner().invoke(cli.app, ["testnet", "conferir"])
    assert bad.exit_code == 2 and "NÃO bate" in bad.output and OTHER_ROBOT_ID in bad.output
