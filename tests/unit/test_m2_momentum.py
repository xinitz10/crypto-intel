"""M2: weekly ranking of the universe, regime filter, trailing exit, point-in-time."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from crypto_intel.core.events import Bar, Direction, Signal
from crypto_intel.core.market import BarInterval
from crypto_intel.strategies.medium.m2_momentum import M2Momentum, M2Params, UniverseMonth

T0 = datetime(2024, 1, 1, tzinfo=UTC)  # a Monday
BTC = "BINANCE:BTCUSDT"
COINS = ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT", "EEEUSDT", "FFFUSDT")
ALL = [BTC, *(f"BINANCE:{c}" for c in COINS)]
PARAMS = M2Params(lookback=10, top_n=2, keep_rank=3, regime_window=20, atr_window=5)


def bar(inst: str, day: int, price: float) -> Bar:
    p = Decimal(str(round(price, 4)))
    open_time = T0 + timedelta(days=day)
    close = open_time + timedelta(days=1, seconds=2)
    return Bar(
        event_id=f"bar:{inst}:1d:{day}",
        event_time=close,
        available_time=close,
        instrument=inst,
        interval=BarInterval.D1,
        open_time=open_time,
        open=p,
        high=p * Decimal("1.01"),
        low=p * Decimal("0.99"),
        close=p,
        volume=Decimal(10),
        quote_volume=p * 10,
        trades=100,
    )


def wobble(day: int, inst: str) -> float:
    return 1 + 0.003 * ((day * 7 + len(inst) * 3 + sum(map(ord, inst))) % 5 - 2)


def run(
    strat: M2Momentum, days: int, price: Callable[[str, int], float | None]
) -> list[tuple[int, Signal]]:
    out: list[tuple[int, Signal]] = []
    for d in range(days):
        for inst in sorted(ALL):
            p = price(inst, d)
            if p is not None:
                out += [(d, s) for s in strat.on_bar(bar(inst, d, p))]
    return out


def trending(inst: str, day: int) -> float:
    """BTC rises slowly; each coin rises at its own speed (FFF fastest, AAA flat)."""
    if inst == BTC:
        return 40_000 * (1.002**day) * wobble(day, inst)
    speed = {c: k for k, c in enumerate(COINS)}[inst.split(":")[1]] * 0.004
    return 10 * ((1 + speed) ** day) * wobble(day, inst)


def strat(**kw: object) -> M2Momentum:
    months = [UniverseMonth(T0, frozenset(ALL[1:]))]
    return M2Momentum(universe=months, params=PARAMS, **kw)  # type: ignore[arg-type]


def test_buys_the_strongest_on_sundays_only() -> None:
    signals = run(strat(), 60, trending)
    longs = [(d, s) for d, s in signals if s.direction is Direction.LONG]
    assert longs, "no entries"
    assert {s.instrument for _, s in longs} == {"BINANCE:FFFUSDT", "BINANCE:EEEUSDT"}
    assert all((T0 + timedelta(days=d)).weekday() == 6 for d, _ in longs)
    assert all(s.invalidation_price is not None for _, s in longs)
    assert all(s.rationale["resize"] == 0.0 for _, s in longs)
    # decided at the close of the day, never earlier
    assert all(s.available_time == T0 + timedelta(days=d + 1, seconds=2) for d, s in longs)
    # entered once each: no re-entry while held
    assert len(longs) == 2


def test_nothing_before_the_warmup_and_cash_when_btc_falls() -> None:
    early = run(strat(), PARAMS.warmup - 1, trending)
    assert early == []

    def falling(inst: str, day: int) -> float:
        if inst == BTC:
            return 40_000 * (0.995**day)
        return trending(inst, day)

    assert run(strat(), 60, falling) == []


def test_regime_turning_off_sells_everything() -> None:
    def crash(inst: str, day: int) -> float:
        p = trending(inst, day)
        return p * 0.5 if inst == BTC and day >= 45 else p

    signals = run(strat(), 50, crash)
    flats = [(d, s) for d, s in signals if s.direction is Direction.FLAT]
    assert flats and all(d == 45 and s.rationale["reason"] == "regime" for d, s in flats)
    assert {s.instrument for _, s in flats} == {"BINANCE:FFFUSDT", "BINANCE:EEEUSDT"}


def test_trailing_exit_never_goes_down() -> None:
    def drop(inst: str, day: int) -> float:
        p = trending(inst, day)
        if inst == "BINANCE:FFFUSDT" and day >= 40:
            return trending(inst, 39) * 0.8  # a 20% fall: below 3 x ATR (~3%) of the trail
        return p

    signals = run(strat(), 45, drop)
    exits = [s for _, s in signals if s.direction is Direction.FLAT]
    assert [s.instrument for s in exits] == ["BINANCE:FFFUSDT"]
    assert exits[0].rationale["reason"] == "stop"


def test_rank_tolerance_and_universe_change() -> None:
    # the universe drops FFF from day 49 (the 1st of a "month")
    months = [
        UniverseMonth(T0, frozenset(ALL[1:])),
        UniverseMonth(T0 + timedelta(days=49), frozenset(ALL[1:-1])),
    ]
    s = M2Momentum(universe=months, params=PARAMS)
    signals = run(s, 60, trending)
    fff = [(d, x.direction) for d, x in signals if x.instrument == "BINANCE:FFFUSDT"]
    # bought on a Sunday, sold on the first Sunday after it left the universe
    assert fff[0][1] is Direction.LONG and fff[-1][1] is Direction.FLAT
    assert fff[-1][0] >= 48 and (T0 + timedelta(days=fff[-1][0])).weekday() == 6
    # DDD (third strongest) replaces it
    assert any(
        x.instrument == "BINANCE:DDDUSDT" and x.direction is Direction.LONG for _, x in signals
    )


def test_a_missing_coin_delays_the_decision_to_the_next_bar() -> None:
    def gap(inst: str, day: int) -> float | None:
        if inst == "BINANCE:AAAUSDT" and day == 34:  # its candle of day 34 never comes
            return None
        p = trending(inst, day)
        return p * 0.5 if inst == BTC and day >= 34 else p

    signals = run(strat(), 37, gap)
    flats = [(d, x) for d, x in signals if x.direction is Direction.FLAT]
    assert flats and all(x.rationale["reason"] == "regime" for _, x in flats)
    # the day-34 decision waited for the first candle of day 35 (closed at day 36)
    assert all(d == 35 for d, _ in flats)
    assert all(x.available_time == T0 + timedelta(days=36, seconds=2) for _, x in flats)


def test_params_are_checked() -> None:
    with pytest.raises(ValueError, match="top_n"):
        M2Params(top_n=4, keep_rank=3)
    with pytest.raises(ValueError, match="lookback"):
        M2Params(lookback=1)
