"""M4: uptrend + negative funding entry, waits for BTC's candle, four exits, point-in-time."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId
from crypto_intel.core.market import BarInterval
from crypto_intel.strategies.medium.m2_momentum import UniverseMonth
from crypto_intel.strategies.medium.m4_squeeze import BTC, M4Params, M4Squeeze

T0 = datetime(2024, 1, 1, tzinfo=UTC)
AAA = "BINANCE:AAAUSDT"  # sorts before BTC: its candle arrives first each day
PARAMS = M4Params(trend_window=5, slope_lag=2, regime_window=5, atr_window=3, warmup_bars=8)
Price = Callable[[str, int], float | None]


@dataclass
class FakeFunding:
    rate: Callable[[datetime], float | None] = lambda _at: -0.0001
    asked: list[tuple[datetime, timedelta]] = field(
        default_factory=list[tuple[datetime, timedelta]]
    )

    def funding_mean(self, instrument: str, at: datetime, window: timedelta) -> float | None:
        self.asked.append((at, window))
        return self.rate(at)


def close_time(day: int) -> datetime:
    return T0 + timedelta(days=day + 1, seconds=2)


def bar(inst: str, day: int, price: float) -> Bar:
    p = Decimal(str(round(price, 4)))
    open_time = T0 + timedelta(days=day)
    return Bar(
        event_id=f"bar:{inst}:1d:{day}",
        event_time=close_time(day),
        available_time=close_time(day),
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


def rising(inst: str, day: int) -> float:
    return (100.0 if inst == AAA else 40_000.0) * (1 + 0.01 * day)


def strat(
    funding: FakeFunding | None = None, months: list[UniverseMonth] | None = None
) -> M4Squeeze:
    return M4Squeeze(
        funding=funding or FakeFunding(),
        universe=months or [UniverseMonth(T0, frozenset({AAA, BTC}))],
        params=PARAMS,
    )


def run(s: M4Squeeze, days: range, price: Price) -> list[tuple[int, Signal]]:
    out: list[tuple[int, Signal]] = []
    for d in days:
        for inst in (AAA, BTC):
            p = price(inst, d)
            if p is not None:
                out += [(d, sig) for sig in s.on_bar(bar(inst, d, p))]
    return out


def test_buys_coins_in_an_uptrend_with_negative_funding() -> None:
    funding = FakeFunding()
    signals = run(strat(funding), range(12), rising)
    first = {sig.instrument: (d, sig) for d, sig in reversed(signals)}
    assert set(first) == {AAA, BTC}
    for inst, (d, sig) in first.items():
        assert sig.direction is Direction.LONG
        assert sig.sleeve is SleeveId.MEDIUM
        assert d == PARAMS.warmup - 1  # first day after warm-up
        assert sig.available_time == close_time(d)  # decided at that close, never earlier
        assert sig.invalidation_price is not None
        assert sig.invalidation_price < Decimal(str(rising(inst, d)))
        assert sig.rationale["resize"] == 0.0
    assert all(at <= close_time(11) and w == timedelta(days=3) for at, w in funding.asked)
    assert len([s for _, s in signals if s.direction is Direction.LONG]) == 2  # no repeats


def test_no_entry_without_the_crowd_short() -> None:
    assert run(strat(FakeFunding(lambda _at: 0.0001)), range(12), rising) == []
    assert run(strat(FakeFunding(lambda _at: 0.0)), range(12), rising) == []
    assert run(strat(FakeFunding(lambda _at: None)), range(12), rising) == []  # no data


def test_no_entry_when_btc_is_below_its_average() -> None:
    def btc_falls(inst: str, day: int) -> float:
        return rising(inst, day) if inst == AAA else 40_000.0 * (1 - 0.01 * day)

    assert run(strat(), range(12), btc_falls) == []


def test_no_entry_without_a_rising_trend_or_outside_the_universe() -> None:
    def flat(inst: str, day: int) -> float:
        return 100.0 if inst == AAA else rising(inst, day)

    assert {s.instrument for _, s in run(strat(), range(12), flat)} == {BTC}
    only_btc = [UniverseMonth(T0, frozenset({BTC}))]
    assert {s.instrument for _, s in run(strat(months=only_btc), range(12), rising)} == {BTC}


def test_waits_for_btc_and_drops_the_day_without_it() -> None:
    first_day = PARAMS.warmup - 1

    def btc_missing_once(inst: str, day: int) -> float | None:
        return None if inst == BTC and day == first_day else rising(inst, day)

    signals = run(strat(), range(12), btc_missing_once)
    aaa = [(d, s) for d, s in signals if s.instrument == AAA]
    assert [d for d, _ in aaa] == [first_day + 1]  # not on the day without BTC's close
    assert aaa[0][1].available_time == close_time(first_day + 1)


def exits(
    after: Price,
    days: int = 4,
    funding: FakeFunding | None = None,
    months: list[UniverseMonth] | None = None,
) -> list[tuple[int, Signal]]:
    s = strat(funding, months)
    entry = run(s, range(PARAMS.warmup), rising)
    assert {sig.instrument for _, sig in entry} == {AAA, BTC}
    start = PARAMS.warmup
    out = run(s, range(start, start + days), after)
    return [(d, sig) for d, sig in out if sig.instrument == AAA]


def aaa_then(path: Callable[[int], float]) -> Price:
    return lambda inst, day: path(day) if inst == AAA else rising(inst, day)


def test_leaves_below_the_protective_exit() -> None:
    top = rising(AAA, PARAMS.warmup - 1)
    out = exits(aaa_then(lambda _d: top * 0.80))
    assert [(s.direction, s.rationale["reason"]) for _, s in out] == [(Direction.FLAT, "proteção")]


def test_leaves_when_the_trend_breaks() -> None:
    top = rising(AAA, PARAMS.warmup - 1)
    wide = dataclasses.replace(PARAMS, stop_atr=Decimal(30))
    s = M4Squeeze(
        funding=FakeFunding(), universe=[UniverseMonth(T0, frozenset({AAA, BTC}))], params=wide
    )
    run(s, range(PARAMS.warmup), rising)
    out = run(
        s,
        range(PARAMS.warmup, PARAMS.warmup + 4),
        aaa_then(lambda d: top * (1 - 0.02 * (d - PARAMS.warmup + 1))),
    )
    aaa = [sig for _, sig in out if sig.instrument == AAA]
    assert [(x.direction, x.rationale["reason"]) for x in aaa] == [(Direction.FLAT, "tendência")]


def test_leaves_when_the_crowd_turns_euphoric() -> None:
    turn = close_time(PARAMS.warmup + 1)
    funding = FakeFunding(lambda at: 0.0005 if at >= turn else -0.0001)
    out = exits(rising, funding=funding)
    assert [(d, s.rationale["reason"]) for d, s in out] == [(PARAMS.warmup + 1, "otimismo")]


def test_leaves_when_the_coin_leaves_the_universe() -> None:
    feb = datetime(2024, 1, 1 + PARAMS.warmup + 1, tzinfo=UTC)
    months = [UniverseMonth(T0, frozenset({AAA, BTC})), UniverseMonth(feb, frozenset({BTC}))]
    out = exits(rising, months=months)
    assert [s.rationale["reason"] for _, s in out] == ["universo"]
    assert out[0][1].available_time >= feb
