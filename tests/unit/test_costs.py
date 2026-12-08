"""Cost model (F2.05): fees, spread and slippage, hand-checked."""

from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.core.costs import CostModel, FeeSchedule, cost_to_risk, load_fee_schedule

D = Decimal
FEES = FeeSchedule(maker=D("0.00075"), taker=D("0.00075"))


def test_loads_official_fee_file(repo_root: Path) -> None:
    schedule = load_fee_schedule(repo_root / "configs" / "fees" / "binance.yaml")
    # Regular tier paying with BNB (configs/fees/binance.yaml, verified 2026-12-08)
    assert schedule.taker == D("0.00075")
    assert schedule.maker == D("0.00075")
    assert schedule.source.startswith("https://www.binance.com")


def test_fee_file_without_bnb(tmp_path: Path) -> None:
    path = tmp_path / "fees.yaml"
    path.write_text(
        "tiers:\n  regular:\n    maker: '0.001'\n    taker: '0.001'\n"
        "    maker_with_bnb: '0.00075'\n    taker_with_bnb: '0.00075'\n"
        "active_tier: regular\npay_fees_with_bnb: false\n",
        encoding="utf-8",
    )
    assert load_fee_schedule(path).taker == D("0.001")


def test_taker_order_cost_by_hand() -> None:
    model = CostModel(FEES, spread_bps={"BTCUSDT": D("0.2")}, depth_1pct={"BTCUSDT": D(2_000_000)})
    cost = model.estimate("BTCUSDT", D(1000))
    assert cost.fee == D("0.75")  # 0.075%
    assert cost.half_spread == D("0.01")  # 1000 x 0.2 bps / 2
    # linear: 1000 x 0.5 x (1000 / 2,000,000) x 1% = 0.0025
    # square root: 1000 x 0.2 x sqrt(0.0005) x 1% = 0.04472... (wins for a small order)
    assert round(cost.slippage, 5) == D("0.04472")
    assert round(cost.total, 4) == D("0.8047")


def test_unknown_symbol_is_pessimistic() -> None:
    model = CostModel(FEES)
    cost = model.estimate("NEWUSDT", D(1000))
    assert cost.half_spread == D("0.5")  # 10 bps / 2: the universe's maximum
    # 50k USDT within 1% (the universe's minimum): 1000 x 0.2 x sqrt(0.02) x 1%
    assert round(cost.slippage, 4) == D("0.2828")


def test_slippage_grows_faster_than_size() -> None:
    model = CostModel(FEES)
    small = model.estimate("X", D(1000)).slippage
    big = model.estimate("X", D(10_000)).slippage
    huge = model.estimate("X", D(20_000)).slippage
    assert big > small * 10  # more per unit as the order grows
    assert big == D(10)  # large orders follow the linear rule: 10k x 0.5 x 0.2 x 1%
    assert huge == big * 4


def test_maker_and_round_trip() -> None:
    model = CostModel(FeeSchedule(maker=D("0.0005"), taker=D("0.001")))
    assert model.estimate("X", D(1000), maker=True).total == D("0.5")
    leg = model.estimate("X", D(1000))
    assert model.round_trip("X", D(1000)).total == leg.total * 2


def test_cost_to_risk() -> None:
    # 1000 USDT position, stop 5% below: 50 USDT at risk
    assert cost_to_risk(D("2.5"), D(50)) == D("0.05")
    with pytest.raises(ValueError, match="stop"):
        cost_to_risk(D(1), D(0))


def test_invalid_inputs() -> None:
    model = CostModel(FEES, depth_1pct={"X": D(0)})
    with pytest.raises(ValueError, match="negative"):
        model.estimate("Y", D(-1))
    with pytest.raises(ValueError, match="depth"):
        model.estimate("X", D(1))
