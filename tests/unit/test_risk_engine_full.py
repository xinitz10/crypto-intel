"""Risk engine complete (F4.01): every new check, strict mode, and the invariants."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, FeeSchedule
from crypto_intel.core.events import RiskDecision, SleeveId, TargetPosition
from crypto_intel.core.symbol_rules import parse_exchange_info
from crypto_intel.risk.engine import (
    RiskEngine,
    RiskLimits,
    RiskState,
    StrategyRiskState,
    check_price_deviation,
)
from crypto_intel.risk.kill_switch import KillLevel

D = Decimal
T = datetime(2026, 12, 13, 12, tzinfo=UTC)
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "binance_api"
_RAW = json.loads((FIXTURE / "exchange_info_btc_pepe.json").read_bytes())
BTC = {r.symbol: r for r in parse_exchange_info(_RAW)}["BTCUSDT"]
LIMITS = RiskLimits(
    max_cost_to_risk=D("0.20"),
    daily_loss=D("0.01"),
    max_drawdown=D("0.15"),
    drawdown_scope=frozenset({SleeveId.MEDIUM, SleeveId.SHORT}),
    max_asset_fraction=D("0.20"),
    max_trade_risk=D("0.0025"),
    max_order_fraction=D("0.25"),
    max_price_deviation=D("0.02"),
    max_orders_per_minute=10,
    averaging_allowed=frozenset({"L2"}),
    strategy_max_allocation=D("0.5"),
    strategy_max_drawdown=D("0.10"),
    strategy_max_losses=5,
    strategy_pause=timedelta(hours=24),
    max_depeg=D("0.02"),
)
COSTS = CostModel(
    FeeSchedule(maker=D("0.00075"), taker=D("0.00075")),
    spread_bps={"BTCUSDT": D("0.2")},
    depth_1pct={"BTCUSDT": D(2_000_000)},
)
ENGINE = RiskEngine(LIMITS, COSTS)
STRICT = RiskEngine(LIMITS, COSTS, strict=True)
HEALTHY = StrategyRiskState(equity=D(4000), peak_equity=D(4000))


def target(qty: str, stop: str | None = "96000", strategy: str = "M1") -> TargetPosition:
    return TargetPosition(
        event_id="t1",
        event_time=T,
        available_time=T,
        sleeve=SleeveId.MEDIUM,
        strategy_id=strategy,
        instrument="BINANCE:BTCUSDT",
        target_qty=D(qty),
        signal_id="s1",
        stop_price=D(stop) if stop else None,
    )


FULL = RiskState(
    price=D(100_000),
    current_qty=D(0),
    sleeve_equity=D(4000),
    sleeve_equity_day_start=D(4000),
    scope_equity=D(8000),
    scope_peak_equity=D(8000),
    mid_price=D(100_000),
    available_cash=D(4000),
    orders_last_minute=0,
    has_open_order=False,
    sleeve_positions_value=D(0),
    strategy=HEALTHY,
    stablecoin_usd=D(1),
    exchange_healthy=True,
)


def failed(decision: RiskDecision) -> set[str]:
    return {c.name for c in decision.checks if not c.passed}


def detail(decision: RiskDecision, name: str) -> str:
    return next(c.detail for c in decision.checks if c.name == name)


def test_full_state_normal_entry_is_approved_in_strict_mode() -> None:
    d = STRICT.evaluate(target("0.002"), FULL, BTC)  # 200 USDT, 8 USDT at risk
    assert d.approved and d.adjusted_qty == D("0.002"), failed(d)
    names = {c.name for c in d.checks}
    expected = {"fat_finger", "price_deviation", "cash", "order_rate", "duplicate"}
    assert expected | {"depeg", "exchange_health", "gross_exposure"} <= names


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"kill_level": KillLevel.BLOCK_NEW}, "kill_switch"),
        ({"kill_level": KillLevel.FLATTEN_SHORT}, "kill_switch"),
        ({"mid_price": D(97_000)}, "price_deviation"),  # 3.1% away from the book
        ({"available_cash": D(100)}, "cash"),
        ({"orders_last_minute": 10}, "order_rate"),
        ({"has_open_order": True}, "duplicate"),
        ({"sleeve_positions_value": D(3900)}, "gross_exposure"),
        ({"stablecoin_usd": D("0.97")}, "depeg"),
        ({"exchange_healthy": False}, "exchange_health"),
        ({"strategy": replace(HEALTHY, paused=True)}, "strategy_paused"),
        ({"strategy": replace(HEALTHY, equity=D(3600))}, "strategy_drawdown"),  # -10%
        (
            {"strategy": replace(HEALTHY, consecutive_losses=5, last_loss_time=T)},
            "strategy_losses",
        ),
    ],
)
def test_new_vetoes(over: dict[str, object], reason: str) -> None:
    d = STRICT.evaluate(target("0.002"), replace(FULL, **over), BTC)  # type: ignore[arg-type]
    assert not d.approved and d.adjusted_qty is None
    assert reason in failed(d)


def test_losing_streak_pause_ends_after_the_pause() -> None:
    old = replace(HEALTHY, consecutive_losses=7, last_loss_time=T - timedelta(hours=25))
    d = STRICT.evaluate(target("0.002"), replace(FULL, strategy=old), BTC)
    assert d.approved
    assert "7 perdas" in detail(d, "strategy_losses")
    unknown_time = replace(HEALTHY, consecutive_losses=5)  # no time: stays paused
    assert "strategy_losses" in failed(
        STRICT.evaluate(target("0.002"), replace(FULL, strategy=unknown_time), BTC)
    )


def test_fat_finger_vetoes_a_huge_request_instead_of_trimming() -> None:
    d = STRICT.evaluate(target("0.05"), FULL, BTC)  # 5,000 USDT > 25% of 4,000
    assert not d.approved and "fat_finger" in failed(d)


def test_trade_risk_trims() -> None:
    # stop 1% away: 0.008 BTC risks 8 USDT; the cap at 0.25% of 4,000 = 10 USDT -> 0.01
    d = STRICT.evaluate(target("0.008", stop="99000"), FULL, BTC)
    assert d.approved and d.adjusted_qty == D("0.008")
    small = replace(FULL, sleeve_equity=D(2000), sleeve_equity_day_start=D(2000))
    d = STRICT.evaluate(target("0.004", stop="96000"), small, BTC)  # 16 USDT at risk > 5
    assert d.approved and d.adjusted_qty == D("0.00125")
    assert "risco máximo" in detail(d, "trade_risk")


def test_strategy_allocation_trims() -> None:
    busy = replace(FULL, strategy=replace(HEALTHY, held_value=D(1900)))  # room: 100 USDT
    d = STRICT.evaluate(target("0.002"), busy, BTC)
    assert d.approved and d.adjusted_qty == D("0.001")
    full = replace(FULL, strategy=replace(HEALTHY, held_value=D(2500)))  # no room at all
    d = STRICT.evaluate(target("0.002"), full, BTC)
    assert d.approved and d.adjusted_qty == 0  # keeps what it has (nothing)


def test_averaging_down_only_for_dca() -> None:
    holding = replace(FULL, current_qty=D("0.001"), avg_entry_price=D(105_000))
    d = STRICT.evaluate(target("0.002"), holding, BTC)
    assert not d.approved and "averaging_down" in failed(d)
    d = STRICT.evaluate(target("0.002", strategy="L2"), holding, BTC)
    assert d.approved
    above = replace(holding, avg_entry_price=D(95_000))  # adding to a winner is fine
    assert STRICT.evaluate(target("0.002"), above, BTC).approved


def test_strict_mode_fails_closed_on_missing_data() -> None:
    bare = RiskState(
        price=D(100_000),
        current_qty=D(0),
        sleeve_equity=D(4000),
        sleeve_equity_day_start=D(4000),
        scope_equity=D(8000),
        scope_peak_equity=D(8000),
    )
    d = STRICT.evaluate(target("0.002"), bare, BTC)
    assert not d.approved and "state" in failed(d)
    assert "available_cash" in detail(d, "state")
    assert ENGINE.evaluate(target("0.002"), bare, BTC).approved  # backtest mode skips them
    holding = replace(FULL, current_qty=D("0.001"))  # holding without an entry price
    d = STRICT.evaluate(target("0.002"), holding, BTC)
    assert "avg_entry_price" in detail(d, "state")


def test_reduce_passes_even_with_the_kill_switch_and_missing_data() -> None:
    bad = replace(
        FULL,
        current_qty=D("0.01"),
        kill_level=KillLevel.FLATTEN_SHORT,
        exchange_healthy=False,
        mid_price=None,
    )
    d = STRICT.evaluate(target("0", stop=None), bad, BTC)
    assert d.approved and d.adjusted_qty == 0


def test_exchange_max_order_limits() -> None:
    tiny = replace(BTC, max_notional=D(100), max_qty=D(9000))
    assert "pair" in failed(STRICT.evaluate(target("0.002"), FULL, tiny))
    few = replace(BTC, max_notional=D(0), max_qty=D("0.001"))
    assert "pair" in failed(STRICT.evaluate(target("0.002"), FULL, few))


def test_price_deviation_needs_a_book() -> None:
    assert not check_price_deviation(D(1), D(0), D("0.02")).passed


def test_limits_from_project(base_config_path: Path) -> None:
    project = load_config(base_config_path)
    lim = RiskLimits.from_project(project)
    assert lim.max_trade_risk == D("0.0025")
    assert lim.max_order_fraction == D("0.25")
    assert lim.max_price_deviation == D("0.02")
    assert lim.max_orders_per_minute == 10
    assert lim.averaging_allowed == {"L2"}
    assert lim.strategy_max_allocation == D(1)
    assert lim.strategy_max_drawdown == D("0.10")
    assert lim.strategy_max_losses == 5
    assert lim.strategy_pause == timedelta(hours=24)
    assert lim.max_gross_exposure == D(1)
    assert lim.max_depeg == D("0.02")
    sim = RiskLimits.from_project(project, max_asset_fraction=D("0.4"), max_trade_risk=D("0.01"))
    assert sim.max_order_fraction == D("0.4")  # fat-finger never below the asset cap
    assert sim.max_trade_risk == D("0.01")


# -- invariants (Hypothesis) --------------------------------------------------------------

money = st.decimals(min_value=D(0), max_value=D(10_000), places=2)


@settings(max_examples=400, deadline=None)
@given(
    want=st.decimals(min_value=D(0), max_value=D("0.2"), places=5),
    have=st.decimals(min_value=D(0), max_value=D("0.02"), places=5),
    stop_pct=st.decimals(min_value=D("0.001"), max_value=D("0.5"), places=3),
    equity=st.decimals(min_value=D(100), max_value=D(50_000), places=2),
    cash=money,
    held=money,
    sleeve_value=money,
    kill=st.sampled_from(list(KillLevel)),
    mid_shift=st.decimals(min_value=D("-0.05"), max_value=D("0.05"), places=3),
    strict=st.booleans(),
)
def test_no_approved_increase_breaks_a_limit(  # noqa: PLR0913, PLR0917
    want: Decimal,
    have: Decimal,
    stop_pct: Decimal,
    equity: Decimal,
    cash: Decimal,
    held: Decimal,
    sleeve_value: Decimal,
    kill: KillLevel,
    mid_shift: Decimal,
    strict: bool,
) -> None:
    price = D(100_000)
    stop = price * (1 - stop_pct)
    st_ = replace(
        FULL,
        current_qty=have,
        avg_entry_price=price,
        sleeve_equity=equity,
        sleeve_equity_day_start=equity,
        available_cash=cash,
        sleeve_positions_value=sleeve_value,
        strategy=replace(HEALTHY, held_value=held),
        kill_level=kill,
        mid_price=price * (1 + mid_shift),
    )
    engine = STRICT if strict else ENGINE
    d = engine.evaluate(target(str(want), stop=str(stop)), st_, BTC)
    if not d.approved:
        assert any(not c.passed for c in d.checks)
        return
    qty = d.adjusted_qty or D(0)
    assert qty <= want or qty == have  # never more than asked (or than already held)
    if qty <= have:
        return
    # exposure grew: every limit holds
    added = (qty - have) * price
    assert kill is KillLevel.NORMAL
    assert all(c.passed for c in d.checks)
    assert qty * price <= LIMITS.max_asset_fraction * equity
    assert qty * (price - stop) <= D("0.0025") * equity + D("1e-9")
    assert held + qty * price <= D("0.5") * equity
    assert (want - have) * price <= D("0.25") * equity
    assert added <= cash
    assert sleeve_value + added <= equity
    assert abs(mid_shift) <= D("0.02") * (1 + mid_shift) + D("1e-9")


@settings(max_examples=200, deadline=None)
@given(
    want=st.decimals(min_value=D(0), max_value=D("0.01"), places=5),
    extra=st.decimals(min_value=D(0), max_value=D("0.01"), places=5),
    kill=st.sampled_from(list(KillLevel)),
)
def test_reductions_are_always_approved_as_asked(
    want: Decimal, extra: Decimal, kill: KillLevel
) -> None:
    st_ = replace(FULL, current_qty=want + extra, kill_level=kill, exchange_healthy=False)
    d = STRICT.evaluate(target(str(want), stop=None), st_, None)
    assert d.approved and d.adjusted_qty == want
