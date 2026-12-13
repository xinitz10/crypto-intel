"""Risk engine v1 (F2.09): vetoes, trims, and the invariant that risk never adds exposure
beyond the limits."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, FeeSchedule
from crypto_intel.core.events import SleeveId, TargetPosition
from crypto_intel.core.symbol_rules import parse_exchange_info
from crypto_intel.risk.engine import RiskEngine, RiskLimits, RiskState

D = Decimal
T = datetime(2026, 12, 8, 12, tzinfo=UTC)
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "binance_api"
_RAW = json.loads((FIXTURE / "exchange_info_btc_pepe.json").read_bytes())
BTC = {r.symbol: r for r in parse_exchange_info(_RAW)}["BTCUSDT"]
LIMITS = RiskLimits(
    max_cost_to_risk=D("0.20"),
    daily_loss=D("0.01"),
    max_drawdown=D("0.15"),
    drawdown_scope=frozenset({SleeveId.MEDIUM, SleeveId.SHORT}),
    max_asset_fraction=D("0.30"),
)
COSTS = CostModel(
    FeeSchedule(maker=D("0.00075"), taker=D("0.00075")),
    spread_bps={"BTCUSDT": D("0.2")},
    depth_1pct={"BTCUSDT": D(2_000_000)},
)
ENGINE = RiskEngine(LIMITS, COSTS)


def target(
    qty: str, stop: str | None = "95000", sleeve: SleeveId = SleeveId.MEDIUM
) -> TargetPosition:
    return TargetPosition(
        event_id="t1",
        event_time=T,
        available_time=T,
        sleeve=sleeve,
        strategy_id="M1",
        instrument="BINANCE:BTCUSDT",
        target_qty=D(qty),
        signal_id="s1",
        stop_price=D(stop) if stop else None,
    )


def state(**over: str) -> RiskState:
    base = {
        "price": "100000",
        "current_qty": "0",
        "sleeve_equity": "4000",
        "sleeve_equity_day_start": "4000",
        "scope_equity": "8000",
        "scope_peak_equity": "8000",
    }
    base.update(over)
    v = {k: D(x) for k, x in base.items()}
    return RiskState(
        price=v["price"],
        current_qty=v["current_qty"],
        sleeve_equity=v["sleeve_equity"],
        sleeve_equity_day_start=v["sleeve_equity_day_start"],
        scope_equity=v["scope_equity"],
        scope_peak_equity=v["scope_peak_equity"],
    )


def failed(decision: object) -> set[str]:
    return {c.name for c in decision.checks if not c.passed}  # type: ignore[attr-defined]


def test_normal_entry_is_approved() -> None:
    d = ENGINE.evaluate(target("0.002"), state(), BTC)  # 200 USDT, 10 USDT at risk
    assert d.approved and d.adjusted_qty == D("0.002")
    assert failed(d) == set()
    assert any(c.name == "cost_to_risk" for c in d.checks)


def test_cap_trims_instead_of_vetoing() -> None:
    d = ENGINE.evaluate(target("0.02"), state(), BTC)  # 2,000 USDT > 30% of 4,000
    assert d.approved and d.adjusted_qty == D("0.012")  # 1,200 USDT


@pytest.mark.parametrize(
    ("tgt", "st_over", "reason"),
    [
        (target("0.002", stop=None), {}, "stop"),
        (target("0.002", stop="100000"), {}, "stop"),
        (target("0.012", stop="99900"), {}, "cost_to_risk"),  # stop 0.1% away
        (target("0.00004"), {}, "pair"),  # 4 USDT < 5 USDT minimum
        (target("0.002"), {"sleeve_equity": "3950"}, "daily_loss"),  # -1.25% today
        (target("0.002"), {"scope_equity": "6800"}, "drawdown"),  # -15% from peak
        (target("0.002"), {"price": "0"}, "price"),
    ],
)
def test_vetoes(tgt: TargetPosition, st_over: dict[str, str], reason: str) -> None:
    d = ENGINE.evaluate(tgt, state(**st_over), BTC)
    assert not d.approved and d.adjusted_qty is None
    assert reason in failed(d)


def test_reductions_always_pass_even_in_trouble() -> None:
    trouble = state(current_qty="0.01", sleeve_equity="3000", scope_equity="5000", price="0")
    d = ENGINE.evaluate(target("0", stop=None), trouble, None)
    assert d.approved and d.adjusted_qty == 0


def test_drawdown_scope_excludes_long_sleeve() -> None:
    d = ENGINE.evaluate(target("0.002", sleeve=SleeveId.LONG), state(scope_equity="6000"), BTC)
    assert d.approved  # the long sleeve has its own limit (DECISIONS_LOG #2)


def test_unknown_pair_and_full_cap() -> None:
    assert "pair" in failed(ENGINE.evaluate(target("0.002"), state(), None))
    full = ENGINE.evaluate(target("0.02"), state(current_qty="0.012"), BTC)
    assert full.approved and full.adjusted_qty == D("0.012")  # already at the cap: hold


def test_limits_from_project(base_config_path: Path) -> None:
    limits = RiskLimits.from_project(load_config(base_config_path))
    assert limits.max_cost_to_risk == D("0.2")
    assert limits.daily_loss == D("0.01")
    assert limits.max_drawdown == D("0.15")
    assert limits.drawdown_scope == {SleeveId.MEDIUM, SleeveId.SHORT}
    assert limits.max_asset_fraction == D("0.2")  # DECISIONS_LOG #13
    override = RiskLimits.from_project(load_config(base_config_path), max_asset_fraction=D("0.3"))
    assert override.max_asset_fraction == D("0.3")


@settings(max_examples=300, deadline=None)
@given(
    want=st.decimals(min_value=D(0), max_value=D(1), places=5),
    have=st.decimals(min_value=D(0), max_value=D("0.05"), places=5),
    stop_pct=st.decimals(min_value=D("0.001"), max_value=D("0.5"), places=3),
    equity=st.decimals(min_value=D(100), max_value=D(100_000), places=2),
    today=st.decimals(min_value=D("-0.05"), max_value=D("0.05"), places=3),
)
def test_risk_never_adds_exposure_beyond_limits(
    want: Decimal, have: Decimal, stop_pct: Decimal, equity: Decimal, today: Decimal
) -> None:
    price = D(100_000)
    stop = str(price * (1 - stop_pct))
    st_ = state(
        current_qty=str(have),
        sleeve_equity=str(equity * (1 + today)),
        sleeve_equity_day_start=str(equity),
    )
    d = ENGINE.evaluate(target(str(want), stop=stop), st_, BTC)
    if not d.approved:
        return
    qty = d.adjusted_qty or D(0)
    assert qty <= max(want, D(0))  # never more than asked
    if qty > have:  # exposure grew: every limit must hold
        assert qty * price <= LIMITS.max_asset_fraction * st_.sleeve_equity
        assert today > -LIMITS.daily_loss
        assert all(c.passed for c in d.checks)
