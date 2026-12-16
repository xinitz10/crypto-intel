"""M3: buy a coin stretched below its BTC ratio average; five exits; waits for BTC's close."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId
from crypto_intel.core.market import BarInterval
from crypto_intel.strategies.medium.m2_momentum import UniverseMonth
from crypto_intel.strategies.medium.m3_relative import BTC, M3Params, M3Relative

T0 = datetime(2024, 1, 1, tzinfo=UTC)
AAA = "BINANCE:AAAUSDT"  # sorts before BTC: its candle arrives first each day
PARAMS = M3Params(window=20, regime_window=5, atr_window=3, warmup_bars=20, max_days=4)
DROP = 30  # the AAA/BTC ratio falls 8% at this day's close (z about -2.8)
LogRatio = Callable[[int], float]


def close_time(day: int) -> datetime:
    return T0 + timedelta(days=day + 1, seconds=2)


def bar(inst: str, day: int, price: float) -> Bar:
    p = Decimal(str(round(price, 6)))
    return Bar(
        event_id=f"bar:{inst}:1d:{day}",
        event_time=close_time(day),
        available_time=close_time(day),
        instrument=inst,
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


def btc(day: int, falling: bool = False) -> float:
    return 40_000 * (0.995**day if falling else 1.005**day)


def calm(day: int) -> float:
    return 0.02 if day % 2 else -0.02


def drop_then(after: Callable[[int], float]) -> LogRatio:
    return lambda d: calm(d) if d < DROP else -0.08 if d == DROP else after(d)


def strat(params: M3Params = PARAMS, members: frozenset[str] = frozenset({AAA, BTC})) -> M3Relative:
    return M3Relative(universe=[UniverseMonth(T0, members)], params=params)


def run(
    s: M3Relative,
    days: range,
    lr: LogRatio,
    skip_btc: set[int] | None = None,
    falling: bool = False,
) -> list[tuple[int, Signal]]:
    out: list[tuple[int, Signal]] = []
    for d in days:
        out += [(d, x) for x in s.on_bar(bar(AAA, d, btc(d, falling) * math.exp(lr(d)) / 400))]
        if d not in (skip_btc or set()):
            out += [(d, x) for x in s.on_bar(bar(BTC, d, btc(d, falling)))]
    return out


def test_buys_when_the_coin_is_cheap_against_btc() -> None:
    signals = run(strat(), range(DROP + 1), drop_then(calm))
    assert [(d, s.direction) for d, s in signals] == [(DROP, Direction.LONG)]
    sig = signals[0][1]
    assert sig.instrument == AAA and sig.sleeve is SleeveId.MEDIUM
    assert sig.available_time == close_time(DROP)
    assert float(sig.rationale["z"]) <= -2.0
    assert sig.rationale["resize"] == 0.0
    assert sig.invalidation_price is not None


def test_no_entry_without_regime_universe_or_btc_close() -> None:
    assert run(strat(), range(DROP + 1), drop_then(calm), falling=True) == []
    assert run(strat(members=frozenset({BTC})), range(DROP + 1), drop_then(calm)) == []
    assert run(strat(), range(DROP + 1), drop_then(calm), skip_btc={DROP}) == []
    assert run(strat(), range(DROP + 1), calm) == []  # nothing stretched


def reasons(lr: LogRatio, params: M3Params = PARAMS, days: int = 6) -> list[tuple[int, str]]:
    s = strat(params)
    out = run(s, range(DROP + 1 + days), lr)
    assert out[0][1].direction is Direction.LONG
    return [(d, str(x.rationale.get("reason", x.direction.value))) for d, x in out[1:]]


def test_leaves_back_at_the_mean() -> None:
    assert reasons(drop_then(lambda _d: 0.02)) == [(DROP + 1, "média")]


def test_leaves_when_the_relation_breaks() -> None:
    wide = dataclasses.replace(PARAMS, stop_atr=Decimal(10))
    assert reasons(drop_then(lambda _d: -0.5), wide)[0] == (DROP + 1, "quebra")


def test_leaves_below_the_protective_exit() -> None:
    assert reasons(drop_then(lambda _d: -0.5))[0] == (DROP + 1, "proteção")


def test_leaves_after_the_maximum_time() -> None:
    assert reasons(drop_then(lambda _d: -0.07))[0] == (DROP + PARAMS.max_days, "tempo")


def test_leaves_when_the_coin_leaves_the_universe() -> None:
    later = T0 + timedelta(days=DROP + 2)
    s = M3Relative(
        universe=[
            UniverseMonth(T0, frozenset({AAA, BTC})),
            UniverseMonth(later, frozenset({BTC})),
        ],
        params=PARAMS,
    )
    out = run(s, range(DROP + 4), drop_then(lambda _d: -0.07))
    assert [(d, x.rationale.get("reason")) for d, x in out[1:]] == [(DROP + 1, "universo")]
