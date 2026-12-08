from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from crypto_intel.core.clock import (
    Clock,
    NaiveDatetimeError,
    SimulatedClock,
    SystemClock,
    ensure_utc,
)

T0 = datetime(2024, 1, 1, tzinfo=UTC)


def test_system_clock_is_utc_aware() -> None:
    now = SystemClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_clocks_satisfy_protocol() -> None:
    assert isinstance(SystemClock(), Clock)
    assert isinstance(SimulatedClock(T0), Clock)


def test_simulated_clock_rejects_naive_and_non_utc() -> None:
    with pytest.raises(NaiveDatetimeError):
        SimulatedClock(datetime(2024, 1, 1))  # noqa: DTZ001 - intentional naive datetime
    with pytest.raises(NaiveDatetimeError):
        ensure_utc(datetime(2024, 1, 1, tzinfo=timezone(timedelta(hours=-3))))


def test_simulated_clock_cannot_go_backwards() -> None:
    clock = SimulatedClock(T0)
    clock.advance_to(T0 + timedelta(hours=1))
    with pytest.raises(ValueError, match="backwards"):
        clock.advance_to(T0)


@given(st.lists(st.integers(min_value=0, max_value=10**6), min_size=1, max_size=50))
def test_simulated_clock_is_monotonic(offsets: list[int]) -> None:
    clock = SimulatedClock(T0)
    last = clock.now()
    for seconds in sorted(offsets):
        clock.advance_to(T0 + timedelta(seconds=seconds))
        assert clock.now() >= last
        last = clock.now()
