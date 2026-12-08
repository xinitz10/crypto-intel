"""Position sizing v1 (F2.08): size = documented formula."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from crypto_intel.core.config import load_config
from crypto_intel.core.events import Direction, Signal, SleeveId
from crypto_intel.portfolio.sizing import SizingConfig, SizingError, size_signal

T = datetime(2026, 12, 8, 12, tzinfo=UTC)
D = Decimal
CFG = SizingConfig(risk_per_trade=D("0.0025"), max_asset_fraction=D("0.30"))


def signal(direction: Direction = Direction.LONG, stop: str | None = "95") -> Signal:
    return Signal(
        event_id="sig1",
        event_time=T,
        available_time=T,
        sleeve=SleeveId.MEDIUM,
        strategy_id="M1",
        strategy_version="0.1",
        instrument="BINANCE:SOLUSDT",
        direction=direction,
        strength=1.0,
        confidence=1.0,
        horizon=timedelta(days=10),
        valid_until=T + timedelta(hours=1),
        invalidation_price=D(stop) if stop else None,
    )


def test_risk_formula_by_hand() -> None:
    # sleeve of 4,000 USDT, price 100, stop 95: 0.25% x 4000 / 5 = 2 units (200 USDT)
    r = size_signal(
        signal(),
        sleeve=SleeveId.MEDIUM,
        cfg=CFG,
        price=D(100),
        equity=D(4000),
        step_size=D("0.001"),
    )
    assert r.binding == "risk"
    assert r.target.target_qty == D(2)
    assert r.by_cap == D(12)  # 30% x 4000 / 100
    assert r.money_at_risk == D(10)  # 2 x 5 = 0.25% of 4000
    assert r.target.stop_price == D(95)
    assert r.target.causation_id == "sig1"


def test_cap_binds_with_a_tight_stop() -> None:
    # stop 0.1% away: risk would allow 100 units (10,000 USDT); the 30% cap gives 12
    r = size_signal(
        signal(stop="99.9"),
        sleeve=SleeveId.MEDIUM,
        cfg=CFG,
        price=D(100),
        equity=D(4000),
        step_size=D("0.01"),
    )
    assert r.binding == "cap" and r.target.target_qty == D(12)


def test_vol_target_and_rounding() -> None:
    cfg = SizingConfig(D("0.0025"), D("0.30"), vol_target=D("0.20"))
    r = size_signal(
        signal(stop="50"),
        sleeve=SleeveId.MEDIUM,
        cfg=cfg,
        price=D(100),
        equity=D(4000),
        step_size=D("0.1"),
        realized_vol=D("0.80"),
    )
    # risk 0.2, cap 12, vol 0.20/0.80 x 4000 / 100 = 10 -> risk binds; 0.2 stays 0.2
    assert r.binding == "risk" and r.target.target_qty == D("0.2")
    with pytest.raises(SizingError, match="volatility"):
        size_signal(
            signal(),
            sleeve=SleeveId.MEDIUM,
            cfg=cfg,
            price=D(100),
            equity=D(4000),
            step_size=D("0.1"),
        )


def test_flat_and_fail_closed() -> None:
    flat = size_signal(
        signal(Direction.FLAT, stop=None),
        sleeve=SleeveId.MEDIUM,
        cfg=CFG,
        price=D(100),
        equity=D(4000),
        step_size=D("0.01"),
    )
    assert flat.target.target_qty == 0 and flat.binding == "flat" and flat.money_at_risk == 0
    for stop in (None, "100", "101"):
        with pytest.raises(SizingError, match="stop below"):
            size_signal(
                signal(stop=stop),
                sleeve=SleeveId.MEDIUM,
                cfg=CFG,
                price=D(100),
                equity=D(4000),
                step_size=D("0.01"),
            )
    with pytest.raises(SizingError, match="constructor"):
        size_signal(
            signal(), sleeve=SleeveId.SHORT, cfg=CFG, price=D(100), equity=D(1), step_size=D(1)
        )
    with pytest.raises(SizingError):
        size_signal(
            signal(), sleeve=SleeveId.MEDIUM, cfg=CFG, price=D(0), equity=D(1), step_size=D(1)
        )
    for bad in ((D(0), D("0.3")), (D("0.0025"), D(2)), (D("0.1"), D("0.3"))):
        with pytest.raises(SizingError):
            SizingConfig(*bad)
    with pytest.raises(SizingError):
        SizingConfig(D("0.0025"), D("0.3"), vol_target=D(0))


def test_reads_risk_from_project_config(base_config_path: Path) -> None:
    cfg = SizingConfig.from_project(load_config(base_config_path))
    assert cfg.risk_per_trade == D("0.0025")
    assert cfg.max_asset_fraction == D("0.2")  # DECISIONS_LOG #13


@settings(max_examples=200, deadline=None)
@given(
    price=st.decimals(min_value=D("0.0001"), max_value=D("100000"), places=4),
    stop_pct=st.decimals(min_value=D("0.001"), max_value=D("0.9"), places=3),
    equity=st.decimals(min_value=D(0), max_value=D("1000000"), places=2),
)
def test_never_risks_more_than_allowed(price: Decimal, stop_pct: Decimal, equity: Decimal) -> None:
    stop = price * (1 - stop_pct)
    if stop <= 0:
        return
    sig = signal(stop=str(stop))
    r = size_signal(
        sig, sleeve=SleeveId.MEDIUM, cfg=CFG, price=price, equity=equity, step_size=D("0.0001")
    )
    assert r.target.target_qty >= 0
    assert r.money_at_risk <= CFG.risk_per_trade * equity
    assert r.target.target_qty * price <= CFG.max_asset_fraction * equity
