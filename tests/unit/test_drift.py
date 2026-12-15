"""Drift monitor (F4.10): bands from the backtest, reasons, pauses as time intervals."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from crypto_intel.risk.drift import (
    DriftBands,
    Pauses,
    drift_reasons,
    load_bands,
    losing_streak,
    max_drawdown,
    save_bands,
)
from crypto_intel.risk.kill_switch import KillLevel

T0 = datetime(2026, 12, 15, 10, tzinfo=UTC)


def test_drawdown_and_streak() -> None:
    assert max_drawdown([100, 120, 90, 130, 117]) == pytest.approx(0.25)
    assert max_drawdown([]) == 0.0
    assert losing_streak([1, -1, -2, 3, -1, -1, -1, 2]) == 3
    assert losing_streak([]) == 0


def test_bands_from_backtest_have_a_margin_and_floors() -> None:
    bands = DriftBands.from_backtest([100, 110, 99, 120], [5, -1, -1, 3, -2], days=10)
    assert bands.max_drawdown == pytest.approx(0.15)  # 10% x 1.5
    assert bands.max_losing_streak == 3  # 2 x 1.5
    assert bands.max_trades_per_day == 1.5  # 0.5 a day x 3
    quiet = DriftBands.from_backtest([100, 100], [], days=365)
    assert quiet.max_losing_streak == 1 and quiet.max_trades_per_day == 1.0


def test_reasons_in_plain_words() -> None:
    bands = DriftBands(max_drawdown=0.05, max_losing_streak=2, max_trades_per_day=1.0)
    assert drift_reasons(bands, [100, 97, 101], [1, -1, -1], days=5) == []
    reasons = drift_reasons(bands, [100, 90], [-1, -1, -1], days=1)
    assert any("queda de 10.0%" in r for r in reasons)
    assert any("3 perdas seguidas" in r for r in reasons)
    assert not any("por dia" in r for r in reasons)  # one day is too short to judge
    busy = drift_reasons(bands, [100], [1.0] * 9, days=3)
    assert busy == ["3.0 operações por dia passaram do limite de 1.0"]


def test_bands_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "bands.json"
    assert load_bands(path) == {}
    bands = {"t1": DriftBands(0.1, 4, 2.5), "c1": DriftBands(0.2, 3, 1.0)}
    save_bands(path, bands)
    assert load_bands(path) == bands


def test_pauses_are_intervals_seen_by_the_replay(tmp_path: Path) -> None:
    pauses = Pauses(tmp_path / "paused.json")

    def base(_: datetime) -> KillLevel:
        return KillLevel.NORMAL

    assert not pauses.is_paused("t1") and pauses.last_end("t1") is None
    assert pauses.pause("t1", T0, ["motivo"])
    assert not pauses.pause("t1", T0 + timedelta(hours=1), ["outro"])  # already paused
    assert pauses.is_paused("t1") and pauses.reasons("t1") == ["motivo"]
    assert not pauses.is_paused("c1")
    level = pauses.timeline("t1", base)
    assert level(T0 - timedelta(seconds=1)) is KillLevel.NORMAL
    assert level(T0) is KillLevel.BLOCK_NEW
    assert level(T0 + timedelta(days=30)) is KillLevel.BLOCK_NEW
    assert pauses.timeline("c1", base)(T0) is KillLevel.NORMAL

    end = T0 + timedelta(days=2)
    assert pauses.resume("t1", end) and not pauses.resume("t1", end)
    assert pauses.last_end("t1") == end and pauses.reasons("t1") == []
    level = pauses.timeline("t1", base)
    assert level(T0 + timedelta(days=1)) is KillLevel.BLOCK_NEW  # history is kept
    assert level(end) is KillLevel.NORMAL


def test_pause_never_lowers_the_emergency_level(tmp_path: Path) -> None:
    pauses = Pauses(tmp_path / "paused.json")
    pauses.pause("t1", T0, ["motivo"])

    def high(_: datetime) -> KillLevel:
        return KillLevel.CANCEL_OPEN

    assert pauses.timeline("t1", high)(T0) is KillLevel.CANCEL_OPEN
