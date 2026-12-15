"""Drift monitor inside the paper robot (F4.10): pause, stay deterministic, resume."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.events import OrderSide
from crypto_intel.execution.oms import OrderManager
from crypto_intel.interfaces import cli
from crypto_intel.interfaces.paper import (
    BANDS_FILE,
    PAUSES_FILE,
    STATUS_FILE,
    Session,
    daily_summary,
    session_dir,
    start_session,
)
from crypto_intel.risk.drift import DriftBands, Pauses, load_bands, save_bands
from tests.integration.test_m1 import ROOT, START, setup_data
from tests.integration.test_paper import M1, PAPER_START, Robot, write_hourly
from tests.unit.test_recovery import MemoryJournal

STRICT = DriftBands(max_drawdown=0.0, max_losing_streak=99, max_trades_per_day=99.0)
LOOSE = DriftBands(max_drawdown=0.99, max_losing_streak=99, max_trades_per_day=99.0)


@pytest.fixture
def robot(tmp_path: Path) -> Robot:
    setup_data(tmp_path)
    start_session(tmp_path, SimulatedClock(PAPER_START + timedelta(minutes=7)))
    return Robot(tmp_path, MemoryJournal(), [])


def _bands(root: Path, bands: DriftBands) -> None:
    save_bands(session_dir(root) / BANDS_FILE, {"m1": bands})


def test_without_bands_nothing_is_paused(robot: Robot) -> None:
    report = robot.at(40).tick()
    assert report.ok and report.new_pauses == []
    assert not (session_dir(robot.root) / PAUSES_FILE).exists()


def test_inside_the_bands_nothing_is_paused(robot: Robot) -> None:
    _bands(robot.root, LOOSE)
    report = robot.at(40).tick()
    assert report.ok and report.new_pauses == []


def test_outside_the_bands_pauses_and_stays_deterministic(robot: Robot) -> None:
    _bands(robot.root, STRICT)
    report = robot.at(40).tick()
    assert report.ok  # a pause is not a failure: the day still counts
    assert report.new_pauses and report.new_pauses[0].startswith("m1: queda de")
    assert any("pausada pelo monitor de desvio" in n for n in robot.notes)
    paused_at = robot.clock.now()
    status = json.loads((session_dir(robot.root) / STATUS_FILE).read_text())
    assert status["strategies"][0]["paused"] and status["serious_failures"] == 0
    assert "pausada pelo monitor" in daily_summary(status)

    later = robot.at(120).tick()
    assert later.ok and later.divergences == [] and later.new_pauses == []
    oms = robot.journal.load() if robot.journal else OrderManager()
    after = [o for o in oms.orders.values() if o.intent.event_time >= paused_at]
    assert all(o.intent.side is OrderSide.SELL for o in after)  # nothing new is opened

    robot.restart()  # PC turned off and on: same pause, same replay
    again = robot.robot.tick()
    assert again.ok and again.divergences == [] and again.new_orders == 0


def test_resume_measures_again_from_the_resume(robot: Robot) -> None:
    _bands(robot.root, STRICT)
    robot.at(40).tick()
    pauses = Pauses(session_dir(robot.root) / PAUSES_FILE)
    resumed = PAPER_START + timedelta(days=41)
    assert pauses.resume("m1", resumed)
    _bands(robot.root, LOOSE)
    report = robot.at(80).tick()
    assert report.ok and report.divergences == [] and report.new_pauses == []
    assert not pauses.is_paused("m1")


def test_bands_need_a_year_of_history(robot: Robot) -> None:
    session = Session(start=PAPER_START, created=PAPER_START)
    got = robot.robot.history_bands(M1, session)
    assert isinstance(got, str) and "dias de velas" in got


def test_bands_from_the_year_before_the_start(tmp_path: Path) -> None:
    from crypto_intel.interfaces.paper_cli import PAPER_STRATEGIES  # noqa: PLC0415

    t1 = next(s for s in PAPER_STRATEGIES if s.key == "t1")
    setup_data(tmp_path)  # symbol rules
    for symbol, base in (("BTCUSDT", 40_000.0), ("ETHUSDT", 2_000.0)):
        write_hourly(tmp_path, symbol, base, 24 * 380)
    r = Robot(tmp_path, MemoryJournal(), [])
    start = START + timedelta(days=375)
    got = r.robot.history_bands(t1, Session(start=start, created=start))
    assert isinstance(got, DriftBands), got
    assert 0 < got.max_drawdown < 1 and got.max_losing_streak >= 1
    assert got.max_trades_per_day >= 1.0
    m1 = r.robot.history_bands(M1, Session(start=start, created=start))
    assert isinstance(m1, str)  # too little daily history: no bands, said plainly


def test_cli_bands_and_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    run = CliRunner()
    none = run.invoke(cli.app, ["paper", "faixas", "--sem-baixar"])
    assert none.exit_code == 1 and "não iniciado" in none.output
    setup_data(tmp_path)
    start_session(tmp_path, SimulatedClock(PAPER_START))
    short = run.invoke(cli.app, ["paper", "faixas", "--sem-baixar"])
    assert short.exit_code == 1 and "sem faixas" in short.output
    assert load_bands(session_dir(tmp_path) / BANDS_FILE) == {}

    bad = run.invoke(cli.app, ["paper", "retomar", "xx"])
    assert bad.exit_code == 1 and "desconhecida" in bad.output
    idle = run.invoke(cli.app, ["paper", "retomar", "t1"])
    assert idle.exit_code == 0 and "não está pausada" in idle.output
    Pauses(session_dir(tmp_path) / PAUSES_FILE).pause("t1", PAPER_START, ["motivo"])
    done = run.invoke(cli.app, ["paper", "retomar", "t1"])
    assert done.exit_code == 0 and "retomada" in done.output
    assert not Pauses(session_dir(tmp_path) / PAUSES_FILE).is_paused("t1")
