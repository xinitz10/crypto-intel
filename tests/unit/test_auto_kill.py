"""Automatic kill-switch triggers (F4.03)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.config import AutoKillConfig
from crypto_intel.risk.auto_kill import AutoKillMonitor
from crypto_intel.risk.kill_switch import KillLevel, KillSwitch

T = datetime(2026, 12, 15, 12, tzinfo=UTC)
D = Decimal


def make(tmp_path: Path, notify: list[str] | None = None) -> AutoKillMonitor:
    clock = SimulatedClock(T)
    sent = notify if notify is not None else []
    return AutoKillMonitor(KillSwitch(tmp_path, clock), AutoKillConfig(), clock, sent.append)


def test_fresh_data_does_nothing(tmp_path: Path) -> None:
    m = make(tmp_path)
    assert m.check_data("btc 1m", T - timedelta(seconds=180)) is None
    assert m.switch.level is KillLevel.NORMAL


def test_stale_data_blocks_new_and_notifies_once(tmp_path: Path) -> None:
    sent: list[str] = []
    m = make(tmp_path, sent)
    trig = m.check_data("btc 1m", T - timedelta(seconds=181))
    assert trig is not None and trig.rule == "data_stale"
    assert m.switch.level is KillLevel.BLOCK_NEW
    assert m.switch.state.source == "auto:data_stale"
    assert "181 s" in m.switch.state.reason
    m.check_data("btc 1m", T - timedelta(seconds=500))  # same level again: no new alert
    assert len(sent) == 1
    assert "Nível 1" in sent[0] and "ci kill reset" in sent[0]


def test_exchange_errors_need_n_in_a_row(tmp_path: Path) -> None:
    m = make(tmp_path)
    for _ in range(4):
        assert m.record_exchange_call(ok=False, detail="timeout") is None
    assert m.record_exchange_call(ok=True) is None  # a success resets the count
    for _ in range(4):
        m.record_exchange_call(ok=False)
    assert m.switch.level is KillLevel.NORMAL
    trig = m.record_exchange_call(ok=False, detail="HTTP 503")
    assert trig is not None and trig.rule == "exchange_errors"
    assert "5 erros seguidos" in trig.reason and "HTTP 503" in trig.reason
    assert m.switch.level is KillLevel.BLOCK_NEW


@pytest.mark.parametrize("offset_ms", [1001, -1001, 5000])
def test_clock_drift_either_way_blocks(tmp_path: Path, offset_ms: int) -> None:
    m = make(tmp_path)
    trig = m.check_clock(T + timedelta(milliseconds=offset_ms))
    assert trig is not None and trig.rule == "clock_drift"
    assert m.switch.level is KillLevel.BLOCK_NEW


def test_clock_within_limit_is_fine(tmp_path: Path) -> None:
    m = make(tmp_path)
    assert m.check_clock(T - timedelta(milliseconds=999)) is None
    assert m.switch.level is KillLevel.NORMAL


@pytest.mark.parametrize(
    ("side", "fill", "fires"),
    [
        ("buy", D("101.01"), True),  # paid 1.01% more
        ("buy", D("101"), False),  # exactly at the limit
        ("buy", D("90"), False),  # better price never fires
        ("sell", D("98.99"), True),  # received 1.01% less
        ("sell", D("110"), False),
    ],
)
def test_slippage_only_adverse_side(tmp_path: Path, side: str, fill: Decimal, fires: bool) -> None:
    m = make(tmp_path)
    trig = m.check_fill("BTCUSDT", side, D(100), fill)
    assert (trig is not None) is fires
    assert m.switch.level is (KillLevel.BLOCK_NEW if fires else KillLevel.NORMAL)


def test_slippage_bad_inputs(tmp_path: Path) -> None:
    m = make(tmp_path)
    with pytest.raises(ValueError, match="side"):
        m.check_fill("BTCUSDT", "hold", D(100), D(100))
    with pytest.raises(ValueError, match="positive"):
        m.check_fill("BTCUSDT", "buy", D(0), D(100))


def test_reconciliation_divergence_cancels_open(tmp_path: Path) -> None:
    m = make(tmp_path)
    assert m.check_reconciliation(["", "  "]) is None
    diffs = [f"diferença {i}" for i in range(5)]
    trig = m.check_reconciliation(diffs)
    assert trig is not None and trig.level is KillLevel.CANCEL_OPEN
    assert "(+2)" in trig.reason
    assert m.switch.level is KillLevel.CANCEL_OPEN


def test_limits_use_breach_mapping(tmp_path: Path) -> None:
    m = make(tmp_path)
    assert m.check_limits({"daily_loss"}) is None
    trig = m.check_limits({"drawdown"})
    assert trig is not None and trig.level is KillLevel.CANCEL_OPEN


def test_automatic_never_lowers_nor_resets(tmp_path: Path) -> None:
    m = make(tmp_path)
    m.check_reconciliation(["saldo BTC diferente"])
    m.check_data("btc 1m", T - timedelta(hours=1))  # level 1 after level 2: ignored
    assert m.switch.level is KillLevel.CANCEL_OPEN
    assert m.switch.history()[-1]["action"] == "trigger_ignored"


def test_state_survives_restart(tmp_path: Path) -> None:
    m = make(tmp_path)
    m.check_clock(T + timedelta(seconds=3))
    again = KillSwitch(tmp_path, SimulatedClock(T + timedelta(minutes=5)))
    assert again.level is KillLevel.BLOCK_NEW
    assert again.state.source == "auto:clock_drift"


def test_notify_failure_does_not_undo_the_stop(tmp_path: Path) -> None:
    def broken(_: str) -> None:
        raise ConnectionError("sem internet")

    clock = SimulatedClock(T)
    m = AutoKillMonitor(KillSwitch(tmp_path, clock), AutoKillConfig(), clock, broken)
    trig = m.check_data("btc 1m", T - timedelta(hours=1))
    assert trig is not None
    assert m.switch.level is KillLevel.BLOCK_NEW


def test_no_notifier_is_fine(tmp_path: Path) -> None:
    clock = SimulatedClock(T)
    m = AutoKillMonitor(KillSwitch(tmp_path, clock), AutoKillConfig(), clock)
    assert m.check_data("btc 1m", T - timedelta(hours=1)) is not None


@settings(max_examples=60, deadline=None)
@given(st.lists(st.booleans(), max_size=40))
def test_errors_fire_iff_five_failures_in_a_row(
    tmp_path_factory: pytest.TempPathFactory, calls: list[bool]
) -> None:
    m = make(tmp_path_factory.mktemp("k"))
    streak = longest = 0
    for ok in calls:
        m.record_exchange_call(ok)
        streak = 0 if ok else streak + 1
        longest = max(longest, streak)
    expected = KillLevel.BLOCK_NEW if longest >= 5 else KillLevel.NORMAL
    assert m.switch.level is expected


def test_level_timeline_rebuilds_the_log(tmp_path: Path) -> None:
    from crypto_intel.risk.kill_switch import level_timeline  # noqa: PLC0415

    clock = SimulatedClock(T)
    switch = KillSwitch(tmp_path, clock)
    clock.advance_to(T + timedelta(hours=1))
    switch.trigger(KillLevel.BLOCK_NEW, "a", "test")
    clock.advance_to(T + timedelta(hours=2))
    switch.trigger(KillLevel.BLOCK_NEW, "same level", "test")  # ignored
    switch.trigger(KillLevel.CANCEL_OPEN, "b", "test")
    clock.advance_to(T + timedelta(hours=3))
    switch.reset("ok", "Fellipe")
    at = level_timeline(switch.history())
    assert at(T) is KillLevel.NORMAL
    assert at(T + timedelta(minutes=90)) is KillLevel.BLOCK_NEW
    assert at(T + timedelta(hours=2, minutes=1)) is KillLevel.CANCEL_OPEN
    assert at(T + timedelta(hours=3)) is KillLevel.NORMAL
    assert level_timeline([])(T) is KillLevel.NORMAL
