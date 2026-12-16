"""C2: buy a stretched drop after a leverage flush, leave at the mean, protection or time."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from crypto_intel.core.events import Bar, Direction, Signal, SleeveId
from crypto_intel.core.market import BarInterval
from crypto_intel.strategies.medium.m2_momentum import UniverseMonth
from crypto_intel.strategies.short.c2_reversion import C2Params, C2Reversion

T0 = datetime(2024, 3, 1, tzinfo=UTC)
COIN = "BINANCE:AAAUSDT"
H4 = timedelta(hours=4)
PARAMS = C2Params(warmup_bars=21, max_bars=3)
FLUSH_AT = 25  # red candle 100 -> 90, then a green candle 88 -> 89 (bar 26)


@dataclass
class FakePositioning:
    """Open interest ``before``, times ``after / before`` at each flush; fixed funding."""

    before: float | None = 1000.0
    after: float | None = 900.0  # a 10% drop
    rate: float | None = -0.0001
    drops: tuple[datetime, ...] = (T0 + FLUSH_AT * H4,)
    asked: list[datetime] = field(default_factory=list[datetime])

    def open_interest(self, instrument: str, at: datetime) -> float | None:
        self.asked.append(at)
        flushes = sum(1 for d in self.drops if d <= at)
        if flushes == 0:
            return self.before
        if self.before is None or self.after is None:
            return None
        return self.before * (self.after / self.before) ** flushes

    def funding(self, instrument: str, at: datetime) -> float | None:
        self.asked.append(at)
        return self.rate


def bar(i: int, o: float, c: float, inst: str = COIN) -> Bar:
    op, cl = Decimal(str(o)), Decimal(str(c))
    open_time = T0 + i * H4
    close = open_time + H4 + timedelta(seconds=2)
    return Bar(
        event_id=f"bar:{inst}:4h:{i}",
        event_time=close,
        available_time=close,
        instrument=inst,
        interval=BarInterval.H4,
        open_time=open_time,
        open=op,
        high=max(op, cl) + Decimal("0.5"),
        low=min(op, cl) - Decimal("0.5"),
        close=cl,
        volume=Decimal(10),
        quote_volume=cl * 10,
        trades=100,
    )


def flush_path() -> list[tuple[float, float]]:
    """25 calm candles around 100, the flush (100 -> 90) and the first green candle."""
    calm = [(100.0, 100.0 + (0.5 if i % 2 else -0.5)) for i in range(FLUSH_AT)]
    return [*calm, (100.0, 90.0), (88.0, 89.0)]


def strat(pos: FakePositioning | None = None, members: tuple[str, ...] = (COIN,)) -> C2Reversion:
    return C2Reversion(
        positioning=pos or FakePositioning(),
        universe=[UniverseMonth(T0, frozenset(members))],
        params=PARAMS,
    )


def feed(s: C2Reversion, path: list[tuple[float, float]], start: int = 0) -> list[Signal]:
    out: list[Signal] = []
    for i, (o, c) in enumerate(path, start=start):
        out += s.on_bar(bar(i, o, c))
    return out


def test_buys_the_first_green_candle_after_a_flush() -> None:
    s = strat()
    signals = feed(s, flush_path())
    assert len(signals) == 1
    sig = signals[0]
    assert sig.direction is Direction.LONG
    assert sig.sleeve is SleeveId.SHORT
    assert sig.instrument == COIN
    last = bar(FLUSH_AT + 1, 88.0, 89.0)
    assert sig.available_time == last.available_time  # decided at the close, never before
    assert sig.valid_until == last.available_time + timedelta(hours=5)
    assert sig.invalidation_price is not None
    assert sig.invalidation_price < last.low
    assert sig.rationale["resize"] == 0.0
    assert float(sig.rationale["z"]) <= -2.5
    assert abs(float(sig.rationale["oi_drop"]) - 0.1) < 1e-9


def test_reads_futures_data_only_up_to_the_candle_close() -> None:
    pos = FakePositioning()
    feed(strat(pos), flush_path())
    close = bar(FLUSH_AT + 1, 88.0, 89.0).available_time
    assert pos.asked
    assert max(pos.asked) <= close
    assert close - timedelta(days=1) in pos.asked


def test_no_entry_without_a_real_flush() -> None:
    assert feed(strat(FakePositioning(after=980.0)), flush_path()) == []  # OI fell only 2%
    assert feed(strat(FakePositioning(rate=0.0003)), flush_path()) == []  # funding positive
    assert feed(strat(FakePositioning(after=None)), flush_path()) == []  # no published OI
    assert feed(strat(FakePositioning(before=None)), flush_path()) == []
    assert feed(strat(FakePositioning(rate=None)), flush_path()) == []  # no funding


def test_no_entry_on_a_red_candle_or_outside_the_universe() -> None:
    still_falling = [*flush_path()[:-1], (90.0, 85.0)]
    assert feed(strat(), still_falling) == []
    assert feed(strat(members=("BINANCE:BBBUSDT",)), flush_path()) == []


def test_no_entry_during_warm_up() -> None:
    late_warmup = C2Reversion(
        positioning=FakePositioning(),
        universe=[UniverseMonth(T0, frozenset({COIN}))],
        params=C2Params(warmup_bars=100, max_bars=3),
    )
    assert feed(late_warmup, flush_path()) == []


def exits(after: list[tuple[float, float]]) -> list[Signal]:
    s = strat()
    entry = feed(s, flush_path())
    assert len(entry) == 1
    return feed(s, after, start=FLUSH_AT + 2)


def test_leaves_when_the_price_is_back_above_the_mean() -> None:
    out = exits([(89.0, 92.0), (92.0, 101.0)])
    assert [(s.direction, s.rationale["reason"]) for s in out] == [(Direction.FLAT, "média")]


def test_leaves_below_the_protective_exit() -> None:
    out = exits([(89.0, 60.0)])
    assert [(s.direction, s.rationale["reason"]) for s in out] == [(Direction.FLAT, "proteção")]


def test_leaves_after_the_maximum_time() -> None:
    out = exits([(89.0, 89.5), (89.5, 89.0), (89.0, 89.5), (89.5, 89.2)])
    assert [(s.direction, s.rationale["reason"]) for s in out] == [(Direction.FLAT, "tempo")]
    assert out[0].available_time == bar(FLUSH_AT + 4, 1, 1).available_time  # 3rd candle held


def test_can_enter_again_after_leaving() -> None:
    second = FLUSH_AT + 3 + 25
    s = strat(FakePositioning(drops=(T0 + FLUSH_AT * H4, T0 + second * H4)))
    feed(s, flush_path())
    feed(s, [(89.0, 101.0)], start=FLUSH_AT + 2)  # back at the mean: flat
    calm = [(100.0, 100.0 + (0.5 if i % 2 else -0.5)) for i in range(25)]
    again = feed(s, [*calm, (100.0, 90.0), (88.0, 89.0)], start=FLUSH_AT + 3)
    assert [sig.direction for sig in again] == [Direction.LONG]
