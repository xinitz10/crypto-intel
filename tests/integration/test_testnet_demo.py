from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.execution.adapters.binance_testnet import (
    BinanceTestnetClient,
    BinanceTestnetCredentials,
)
from crypto_intel.execution.oms import OrderManager
from crypto_intel.execution.order_journal import OrderJournal
from crypto_intel.interfaces.testnet_demo import TestnetDemo
from crypto_intel.risk.engine import RiskEngine, RiskLimits
from crypto_intel.risk.kill_switch import KillLevel, KillSwitch

ROOT = Path(__file__).resolve().parents[2]
INFO = (ROOT / "tests/fixtures/binance_api/exchange_info_btc_pepe.json").read_bytes()
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
MS = int(NOW.timestamp() * 1000)
FAKE = BinanceTestnetCredentials("key-12345678", "s")  # fake test value, not a secret


class FakeTestnet:
    def __init__(self) -> None:
        self.orders: list[dict[str, str]] = []
        self.open_orders: list[dict[str, str]] = []  # what GET /api/v3/openOrders answers

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "testnet.binance.vision"
        path = request.url.path
        if path == "/api/v3/exchangeInfo":
            return httpx.Response(200, content=INFO)
        if path == "/api/v3/depth":
            return httpx.Response(
                200, json={"bids": [["99990.00", "1"]], "asks": [["100010.00", "1"]]}
            )
        if path == "/api/v3/account":
            balances = [{"asset": "USDT", "free": "10000.00", "locked": "0"}]
            return httpx.Response(200, json={"canTrade": True, "balances": balances})
        if path == "/api/v3/openOrders":
            return httpx.Response(200, json=self.open_orders)
        assert path == "/api/v3/order" and request.method == "POST"
        p = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        self.orders.append(p)
        price = "100010.00" if p["side"] == "BUY" else "99990.00"
        fills = [
            {
                "price": price,
                "qty": p["quantity"],
                "commission": "0.00000020" if p["side"] == "BUY" else "0.02",
                "commissionAsset": "BTC" if p["side"] == "BUY" else "USDT",
                "tradeId": len(self.orders),
            }
        ]
        body: dict[str, Any] = {
            "symbol": "BTCUSDT",
            "orderId": len(self.orders),
            "clientOrderId": p["newClientOrderId"],
            "transactTime": MS,
            "executedQty": p["quantity"],
            "status": "FILLED",
            "fills": fills,
        }
        return httpx.Response(200, json=body)


def demo(
    tmp_path: Path, fake: FakeTestnet, journal: OrderJournal | None = None
) -> tuple[TestnetDemo, KillSwitch]:
    clock = SimulatedClock(NOW)
    http = httpx.Client(transport=httpx.MockTransport(fake))
    client = BinanceTestnetClient(FAKE, clock, client=http)
    market = BinanceMarketClient(client=http, base_url="https://testnet.binance.vision")
    switch = KillSwitch(tmp_path / "state", clock)
    engine = RiskEngine(
        RiskLimits.from_project(load_config(ROOT / "configs/base.yaml")),
        CostModel(load_fee_schedule(ROOT / "configs/fees/binance.yaml")),
        strict=True,
    )
    d = TestnetDemo(
        client, market, switch, engine, clock, tmp_path / "orders.json", journal=journal
    )
    return d, switch


def test_buy_and_sell_through_risk(tmp_path: Path) -> None:
    fake = FakeTestnet()
    d, _ = demo(tmp_path, fake)
    report = d.run(Decimal(20))
    assert report.ok, [(s.title, s.detail) for s in report.steps]
    assert [o["side"] for o in fake.orders] == ["BUY", "SELL"]
    assert fake.orders[0]["quantity"] == "0.00019"  # 20 USDT / 100010, floored to the step
    assert fake.orders[1]["quantity"] == "0.00018"  # minus the fee paid in BTC, floored
    assert report.bought == Decimal("0.00019") and report.sold == Decimal("0.00018")
    oms = OrderManager.load(tmp_path / "orders.json")
    assert len(oms.orders) == 2 and not oms.open_orders()
    assert fake.orders[0]["newClientOrderId"] != fake.orders[1]["newClientOrderId"]


def test_kill_switch_blocks_the_purchase(tmp_path: Path) -> None:
    fake = FakeTestnet()
    d, switch = demo(tmp_path, fake)
    switch.trigger(KillLevel.BLOCK_NEW, "teste", "test")
    report = d.run(Decimal(20))
    assert not report.ok and fake.orders == []
    titles = [s.title for s in report.steps]
    assert "Controle de risco (compra)" in titles and "Botão de emergência" in titles
    assert "kill_switch" in report.steps[-2].detail


def test_cli_without_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BINANCE_TESTNET_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_TESTNET_API_SECRET", raising=False)
    out = CliRunner().invoke(cli.app, ["testnet", "ordem-teste"])
    assert out.exit_code == 1 and "não configurada" in out.output


def test_cli_stops_when_database_is_down(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Database configured but unreachable: stop before any order (fail closed)."""
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", FAKE.api_key)
    monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", FAKE.secret)
    monkeypatch.setenv("POSTGRES_USER", "nobody")
    monkeypatch.setenv("POSTGRES_DB", "nothing")
    monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
    monkeypatch.setenv("POSTGRES_PORT", "1")

    def no_http(*_: object, **__: object) -> None:
        raise AssertionError("no request may leave before the database answers")

    monkeypatch.setattr(httpx.Client, "send", no_http)
    out = CliRunner().invoke(cli.app, ["testnet", "ordem-teste"])
    assert out.exit_code == 1 and "fora do ar" in out.output
    assert "nenhuma ordem foi enviada" in out.output
