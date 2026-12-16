"""M5: trend + stablecoins growing + MVRV below its yearly band; four exits; point-in-time."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

from crypto_intel.backtest.macro import StoredMacro
from crypto_intel.core.events import Bar, Direction, Signal
from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.liquidity import stablecoin_supply_path
from crypto_intel.data.ingest.onchain import onchain_path
from crypto_intel.data.normalize.liquidity import STABLECOIN_SCHEMA
from crypto_intel.data.normalize.onchain import ONCHAIN_SCHEMA
from crypto_intel.strategies.medium.m5_liquidity import M5Liquidity, M5Params, percentile

T0 = datetime(2024, 1, 1, tzinfo=UTC)
BTC = "BINANCE:BTCUSDT"
PARAMS = M5Params(trend_window=5, stable_days=3, atr_window=3, warmup_bars=6, first_entry=None)


@dataclass
class FakeMacro:
    change: Callable[[datetime], float | None] = lambda _at: 0.01
    mvrv: Callable[[datetime], float | None] = lambda _at: 1.0
    history: list[float] = field(default_factory=lambda: [float(v) for v in range(1, 101)])
    asked: list[datetime] = field(default_factory=list[datetime])

    def stablecoin_change(self, at: datetime, days: int) -> float | None:
        self.asked.append(at)
        return self.change(at)

    def mvrv_window(self, instrument: str, at: datetime) -> tuple[float, list[float]] | None:
        value = self.mvrv(at)
        return None if value is None else (value, self.history)


def close_time(day: int) -> datetime:
    return T0 + timedelta(days=day + 1, seconds=2)


def bar(day: int, price: float) -> Bar:
    p = Decimal(str(round(price, 4)))
    return Bar(
        event_id=f"bar:{BTC}:1d:{day}",
        event_time=close_time(day),
        available_time=close_time(day),
        instrument=BTC,
        interval=BarInterval.D1,
        open_time=T0 + timedelta(days=day),
        open=p,
        high=p * Decimal("1.01"),
        low=p * Decimal("0.99"),
        close=p,
        volume=Decimal(10),
        quote_volume=p * 10,
        trades=100,
    )


def run(s: M5Liquidity, prices: list[float]) -> list[tuple[int, Signal]]:
    return [(d, sig) for d, p in enumerate(prices) for sig in s.on_bar(bar(d, p))]


RISING = [100.0 * (1 + 0.01 * d) for d in range(20)]


def test_percentile_is_the_usual_linear_one() -> None:
    assert percentile([1, 2, 3, 4, 5], 80) == pytest.approx(4.2)
    assert percentile([5, 1, 3], 50) == 3
    with pytest.raises(ValueError):
        percentile([], 50)


def test_buys_in_trend_with_money_coming_and_mvrv_low() -> None:
    macro = FakeMacro(mvrv=lambda _at: 50.0)  # below the 80th percentile (~80.2)
    out = run(M5Liquidity(macro=macro, params=PARAMS), RISING)
    assert [(d, s.direction) for d, s in out] == [(5, Direction.LONG)]  # after warm-up
    sig = out[0][1]
    assert sig.invalidation_price is not None and sig.invalidation_price < sig_close(5)
    assert sig.rationale["mvrv"] == 50.0
    assert all(at <= close_time(19) for at in macro.asked)


def test_no_buy_before_the_card_start_date() -> None:
    """Card: buys only from 2022-03 on, whatever the data allows."""
    macro = FakeMacro(mvrv=lambda _at: 50.0)
    late = replace(PARAMS, first_entry=datetime(2100, 1, 1, tzinfo=UTC))
    assert run(M5Liquidity(macro=macro, params=late), RISING) == []
    assert M5Params().first_entry == datetime(2022, 3, 1, tzinfo=UTC)


def sig_close(day: int) -> Decimal:
    return Decimal(str(round(RISING[day], 4)))


@pytest.mark.parametrize(
    ("change", "mvrv"),
    [
        (0.0, 50.0),  # money not growing
        (None, 50.0),  # stablecoins unknown
        (0.01, 90.0),  # MVRV above the entry cap
        (0.01, None),  # MVRV unknown
    ],
)
def test_no_entry_without_every_condition(change: float | None, mvrv: float | None) -> None:
    macro = FakeMacro(change=lambda _at: change, mvrv=lambda _at: mvrv)
    assert run(M5Liquidity(macro=macro, params=PARAMS), RISING) == []


def test_no_entry_below_the_trend() -> None:
    falling = [100.0 * (1 - 0.01 * d) for d in range(20)]
    out = run(M5Liquidity(macro=FakeMacro(mvrv=lambda _at: 50.0), params=PARAMS), falling)
    assert out == []


def exit_reason(macro: FakeMacro, prices: list[float]) -> tuple[int, str]:
    out = run(M5Liquidity(macro=macro, params=PARAMS), prices)
    flats = [(d, s) for d, s in out if s.direction is Direction.FLAT]
    assert flats, out
    d, s = flats[0]
    return d, str(s.rationale["reason"])


def test_exit_when_money_leaves() -> None:
    late = close_time(8)
    macro = FakeMacro(change=lambda at: -0.01 if at >= late else 0.01, mvrv=lambda _at: 50.0)
    assert exit_reason(macro, RISING) == (8, "dinheiro saindo")


def test_exit_on_euphoria() -> None:
    late = close_time(9)
    macro = FakeMacro(mvrv=lambda at: 99.0 if at >= late else 50.0)
    assert exit_reason(macro, RISING) == (9, "euforia")


def test_exit_on_trend_break_even_with_unknown_macro() -> None:
    late = close_time(7)
    macro = FakeMacro(
        change=lambda at: None if at >= late else 0.01,
        mvrv=lambda at: None if at >= late else 50.0,
    )
    prices = RISING[:10] + [RISING[9] * 0.97] * 3
    day, reason = exit_reason(macro, prices)
    assert reason in {"tendência", "proteção"} and day >= 10


def test_exit_on_protection() -> None:
    prices = [*RISING[:8], RISING[7] * 0.5]
    assert exit_reason(FakeMacro(mvrv=lambda _at: 50.0), prices) == (8, "proteção")


# -- StoredMacro: point-in-time reads from the stored tables ------------------------------


def write_tables(root: Path, mvrv_days: int = 400) -> None:
    day0 = datetime(2023, 1, 1, tzinfo=UTC)
    stable = pl.DataFrame(
        [
            {
                "event_time": day0 + timedelta(days=i),
                "available_time": day0 + timedelta(days=i + 1),
                "ingest_time": day0,
                "usd_pegged": 100.0 + i,
            }
            for i in range(mvrv_days)
        ],
        schema=STABLECOIN_SCHEMA,
    )
    path = stablecoin_supply_path(root)
    path.parent.mkdir(parents=True)
    stable.write_parquet(path)
    rows = [
        {
            "asset": "btc",
            "metric": "CapMVRVCur",
            "event_time": day0 + timedelta(days=i),
            "available_time": day0 + timedelta(days=i + 1, hours=3),
            "ingest_time": day0,
            "value": float(i),
            "status": None,
        }
        for i in range(mvrv_days)
    ]
    path = onchain_path(root)
    path.parent.mkdir(parents=True)
    pl.DataFrame(rows, schema=ONCHAIN_SCHEMA).write_parquet(path)


def test_stored_macro_reads_only_what_was_available(tmp_path: Path) -> None:
    write_tables(tmp_path)
    macro = StoredMacro(tmp_path)
    day0 = datetime(2023, 1, 1, tzinfo=UTC)
    at = day0 + timedelta(days=380, hours=2)  # day 379 is out; day 378's MVRV not yet (3h)
    change = macro.stablecoin_change(at, 30)
    assert change == pytest.approx((100 + 379) / (100 + 349) - 1)
    window = macro.mvrv_window(BTC, at)
    assert window is not None
    latest, history = window
    assert latest == 378.0
    assert len(history) == 365 and history[-1] == 378.0 and history[0] == 14.0
    assert macro.mvrv_window("BINANCE:ETHUSDT", at) is None  # no ETH stored


def test_stored_macro_needs_a_full_year_and_fresh_values(tmp_path: Path) -> None:
    write_tables(tmp_path)
    macro = StoredMacro(tmp_path)
    day0 = datetime(2023, 1, 1, tzinfo=UTC)
    assert macro.mvrv_window(BTC, day0 + timedelta(days=300)) is None  # warm-up
    stale = day0 + timedelta(days=410)  # last value (day 399) is 10 days old
    assert macro.stablecoin_change(stale, 30) is None
    assert macro.mvrv_window(BTC, stale) is None
