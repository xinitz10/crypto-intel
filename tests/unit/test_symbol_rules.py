import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.core.symbol_rules import (
    SymbolRules,
    floor_to_step,
    order_violations,
    parse_exchange_info,
    round_price,
    round_quantity,
)

D = Decimal


@pytest.fixture
def rules(repo_root: Path) -> dict[str, SymbolRules]:
    # real exchangeInfo answer for BTCUSDT and PEPEUSDT (2026-12-08)
    path = repo_root / "tests" / "fixtures" / "binance_api" / "exchange_info_btc_pepe.json"
    return {r.symbol: r for r in parse_exchange_info(json.loads(path.read_text()))}


def test_parse_real_exchange_info(rules: dict[str, SymbolRules]) -> None:
    btc, pepe = rules["BTCUSDT"], rules["PEPEUSDT"]
    assert btc.tradable and pepe.tradable
    assert btc.tick_size == D("0.01")
    assert btc.step_size == D("0.00001")
    assert btc.min_notional == D(5)
    assert btc.max_notional == D(9_000_000)
    assert btc.min_notional_applies_to_market
    assert not btc.max_notional_applies_to_market
    assert pepe.tick_size == D("0.00000001")
    assert pepe.step_size == D(1)
    assert pepe.min_notional == D(1)
    # MARKET_LOT_SIZE comes with stepSize/minQty = 0: means "no extra restriction"
    assert pepe.market_step_size == 0
    assert pepe.market_min_qty == 0


def test_rounding_never_rounds_up(rules: dict[str, SymbolRules]) -> None:
    btc = rules["BTCUSDT"]
    assert round_price(btc, D("91234.5678")) == D("91234.56")
    assert round_quantity(btc, D("0.0123456")) == D("0.01234")
    assert round_quantity(rules["PEPEUSDT"], D("1234.99")) == D(1234)
    assert floor_to_step(D("7.7"), D(0)) == D("7.7")  # step 0 = no rounding


def test_valid_order_has_no_violations(rules: dict[str, SymbolRules]) -> None:
    assert order_violations(rules["BTCUSDT"], D("90000.00"), D("0.00200")) == []


def test_order_violations_explain_rejections(rules: dict[str, SymbolRules]) -> None:
    btc = rules["BTCUSDT"]
    problems = order_violations(btc, D("90000.005"), D("0.000015"))
    assert any("passo" in p and "preço" in p for p in problems)
    assert any("quantidade fora do passo" in p for p in problems)
    small = order_violations(btc, D("90000.00"), D("0.00005"))  # 4.5 USDT < 5
    assert small == ["valor da ordem abaixo do mínimo 5.00000000"]


def test_market_orders_use_market_lot_and_notional_flags(
    rules: dict[str, SymbolRules],
) -> None:
    pepe = rules["PEPEUSDT"]
    # step 0 on MARKET_LOT_SIZE: a fractional quantity is not a violation for MARKET
    assert order_violations(pepe, D("0.00000358"), D("500000.5"), market=True) == []
    # min notional applies to MARKET orders (applyMinToMarket = true)
    tiny = order_violations(pepe, D("0.00000358"), D(1000), market=True)
    assert tiny == ["valor da ordem abaixo do mínimo 1.00000000"]


def test_non_trading_symbol_is_rejected(rules: dict[str, SymbolRules]) -> None:
    halted = replace(rules["BTCUSDT"], status="HALT")
    assert "par não negociável (status HALT)" in order_violations(halted, D("90000.00"), D("0.001"))
