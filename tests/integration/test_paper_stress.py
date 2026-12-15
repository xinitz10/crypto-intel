"""Daily stress test inside the paper robot (F4.09): computed every round, in the summary."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.interfaces.paper import (
    STATUS_FILE,
    daily_summary,
    latest_close,
    session_dir,
    start_session,
    stress_lines,
)
from tests.integration.test_m1 import setup_data
from tests.integration.test_paper import PAPER_START, Robot
from tests.unit.test_recovery import MemoryJournal


@pytest.fixture
def robot(tmp_path: Path) -> Robot:
    setup_data(tmp_path)
    start_session(tmp_path, SimulatedClock(PAPER_START + timedelta(minutes=7)))
    return Robot(tmp_path, MemoryJournal(), [])


def test_every_round_stresses_the_whole_portfolio(robot: Robot) -> None:
    report = robot.at(40).tick()
    assert report.ok and report.stress_error is None
    by = {r.key: r for r in report.stress}
    assert set(by) == {"btc_30", "alts_50", "all_30", "depeg_10", "exchange_frozen", "funding"}
    total = by["exchange_frozen"].loss  # everything on the exchange
    equity = sum((s.equity for s in report.statuses), Decimal(0))
    assert abs(total - equity) < Decimal("1")  # same value, prices of the same candles
    assert by["all_30"].loss >= by["btc_30"].loss
    status = json.loads((session_dir(robot.root) / STATUS_FILE).read_text())
    assert len(status["stress"]) == 6 and status["stress_error"] is None
    text = daily_summary(status)
    assert "Teste de estresse" in text and "Pior caso:" in text
    assert "não se aplica" in text and "congelada" in text


def test_latest_close_uses_the_newest_candle(robot: Robot) -> None:
    now = PAPER_START + timedelta(days=40)
    price = latest_close(robot.root, "BINANCE:BTCUSDT", now)
    later = latest_close(robot.root, "BINANCE:BTCUSDT", now + timedelta(days=100))
    assert price is not None and later is not None and price != later  # never the future
    assert latest_close(robot.root, "BINANCE:BTCUSDT", PAPER_START - timedelta(days=400)) is None
    assert latest_close(robot.root, "BINANCE:PEPEUSDT", now) is None


def test_stress_lines_say_when_a_price_is_missing() -> None:
    assert stress_lines({}) == []
    lines = stress_lines({"stress_error": "sem preço para PEPE", "stress": []})
    assert lines == ["⚠️ Teste de estresse não calculado: sem preço para PEPE"]
