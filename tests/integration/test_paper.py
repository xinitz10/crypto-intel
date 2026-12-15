"""Paper robot (F4.11): replay from a fixed start, resume after a restart, never diverge."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.config import AutoKillConfig, load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import BarInterval, OrderStatus
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.execution.oms import OrderManager
from crypto_intel.interfaces import cli
from crypto_intel.interfaces.paper import (
    STATUS_FILE,
    PaperRobot,
    PaperStrategy,
    load_session,
    session_dir,
    start_session,
)
from crypto_intel.risk.auto_kill import AutoKillMonitor
from crypto_intel.risk.kill_switch import KillLevel, KillSwitch
from crypto_intel.strategies.medium.m1_trend import M1Params, M1Trend
from tests.integration.test_m1 import FEES, ROOT, START, setup_data
from tests.unit.test_recovery import MemoryJournal

D = Decimal
PAPER_START = START + timedelta(days=130)
M1 = PaperStrategy(
    "m1", M1Trend, BarInterval.D1, ("BTCUSDT", "ETHUSDT"), D(4000), M1Params().warmup
)


class Robot:
    """A robot plus its clock; ``restart`` builds a new robot on the same disk/journal."""

    def __init__(self, root: Path, journal: MemoryJournal | None, notes: list[str]) -> None:
        self.root = root
        self.journal = journal
        self.notes = notes
        self.clock = SimulatedClock(PAPER_START + timedelta(minutes=30))
        self.robot = self.restart()

    def restart(self) -> PaperRobot:
        switch = KillSwitch(self.root / "state", self.clock)
        project = load_config(ROOT / "configs" / "base.yaml")
        self.robot = PaperRobot(
            root=self.root,
            clock=self.clock,
            market=BinanceMarketClient(),
            switch=switch,
            monitor=AutoKillMonitor(switch, AutoKillConfig(), self.clock),
            strategies=(M1,),
            project=project,
            costs=CostModel(load_fee_schedule(FEES)),
            rules=latest_symbol_rules(self.root),
            journal=self.journal,
            notify=self.notes.append,
            download=False,
        )
        return self.robot

    def at(self, days: float) -> PaperRobot:
        self.clock.advance_to(PAPER_START + timedelta(days=days, minutes=30))
        return self.robot


@pytest.fixture
def robot(tmp_path: Path) -> Robot:
    setup_data(tmp_path)
    session, created = start_session(tmp_path, SimulatedClock(PAPER_START + timedelta(minutes=7)))
    assert created and session.start == PAPER_START
    return Robot(tmp_path, MemoryJournal(), [])


def test_session_is_created_once(tmp_path: Path) -> None:
    first, created = start_session(tmp_path, SimulatedClock(PAPER_START))
    again, created_again = start_session(tmp_path, SimulatedClock(PAPER_START + timedelta(days=3)))
    assert created and not created_again and again == first
    assert load_session(tmp_path) == first


def test_tick_needs_a_session(tmp_path: Path) -> None:
    setup_data(tmp_path)
    r = Robot.__new__(Robot)
    r.root, r.journal, r.notes = tmp_path, None, []
    r.clock = SimulatedClock(PAPER_START)
    with pytest.raises(RuntimeError, match="ci paper iniciar"):
        r.restart().tick()


def test_trades_only_after_the_start_and_reports(robot: Robot) -> None:
    report = robot.at(0).tick()
    assert report.ok and report.new_fills == []  # an order may wait for the next candle
    report = robot.at(40).tick()
    assert report.ok, report.data_errors + report.divergences
    assert report.new_fills  # the orders of day 0 filled on the next candles
    assert robot.notes and "Treino" in robot.notes[-1]
    oms = robot.journal.load() if robot.journal else OrderManager()
    assert all(o.intent.event_time >= PAPER_START for o in oms.orders.values())
    status = json.loads((session_dir(robot.root) / STATUS_FILE).read_text())
    assert status["ok"] and status["strategies"][0]["key"] == "m1"
    assert len(status["days_running"]) == 2  # day 0 and day 40 ran without problems


def test_restart_resumes_without_divergence_or_duplicates(robot: Robot) -> None:
    robot.at(40).tick()
    before = robot.journal.load() if robot.journal else OrderManager()
    robot.restart()  # PC turned off and on: a brand-new robot reads the same journal
    again = robot.robot.tick()
    assert again.ok and again.new_orders == 0 and again.new_fills == []
    after = robot.journal.load() if robot.journal else OrderManager()
    assert {k: v.to_record() for k, v in after.orders.items()} == {
        k: v.to_record() for k, v in before.orders.items()
    }
    later = robot.at(80).tick()  # and keeps going
    assert later.ok and robot.robot.switch.level is KillLevel.NORMAL


def test_file_only_mode_also_resumes(tmp_path: Path) -> None:
    setup_data(tmp_path)
    start_session(tmp_path, SimulatedClock(PAPER_START))
    r = Robot(tmp_path, None, [])
    first = r.at(40).tick()
    assert first.ok and first.new_orders > 0
    r.restart()
    second = r.robot.tick()
    assert second.ok and second.new_orders == 0 and second.new_fills == []


def test_tampered_journal_is_a_divergence(robot: Robot) -> None:
    robot.at(40).tick()
    assert robot.journal is not None
    coid, row = next(iter(robot.journal.rows.items()))
    row["intent"]["quantity"] = "123"  # type: ignore[index]
    report = robot.at(41).tick()
    assert not report.ok and any(coid in d for d in report.divergences)
    assert robot.robot.switch.level is KillLevel.CANCEL_OPEN


def test_forgotten_order_is_a_divergence(robot: Robot) -> None:
    robot.at(40).tick()
    assert robot.journal is not None
    ghost = next(iter(robot.journal.rows.values()))
    fake = json.loads(json.dumps(ghost))
    fake["intent"]["client_order_id"] = "m-m1trend-ffffffffffffffffffff"
    robot.journal.rows["m-m1trend-ffffffffffffffffffff"] = fake
    report = robot.at(41).tick()
    assert any("não aparece mais" in d for d in report.divergences)


def test_emergency_button_blocks_new_entries_in_the_replay(robot: Robot) -> None:
    robot.at(40).tick()
    assert robot.journal is not None and robot.journal.rows  # without the button: orders
    blocked_root = robot.root.parent / "blocked"
    setup_data(blocked_root)
    start_session(blocked_root, SimulatedClock(PAPER_START))
    early = KillSwitch(blocked_root / "state", SimulatedClock(PAPER_START - timedelta(hours=1)))
    early.trigger(KillLevel.BLOCK_NEW, "teste", "test")  # pressed before the start
    other = Robot(blocked_root, MemoryJournal(), [])
    report = other.at(40).tick()
    oms = other.journal.load() if other.journal else OrderManager()
    assert report.new_orders == 0 and not oms.orders
    assert report.kill_level == int(KillLevel.BLOCK_NEW)


def test_late_data_blocks_new_orders(robot: Robot) -> None:
    report = robot.at(400).tick()  # the fixture data ends at day 350 after the start
    assert not report.ok and any("dados atrasados" in e for e in report.data_errors)
    assert robot.robot.switch.level is KillLevel.BLOCK_NEW


def test_rejected_and_filled_statuses(robot: Robot) -> None:
    robot.at(80).tick()
    oms = robot.journal.load() if robot.journal else OrderManager()
    statuses = {o.status for o in oms.orders.values()}
    assert statuses <= {OrderStatus.FILLED, OrderStatus.REJECTED, OrderStatus.NEW}
    assert OrderStatus.FILLED in statuses


def test_broken_telegram_never_stops_the_robot(robot: Robot) -> None:
    def broken(_: str) -> None:
        raise ConnectionError("sem internet")

    robot.robot.notify = broken
    assert robot.at(40).tick().ok


def test_download_errors_feed_the_exchange_trigger(robot: Robot) -> None:
    class Down(BinanceMarketClient):
        def klines_raw(self, *_: object, **__: object) -> bytes:  # type: ignore[override]
            raise ConnectionError("fora do ar")

    robot.robot.market = Down()
    robot.robot.download = True
    reports = [robot.at(0).tick() for _ in range(3)]  # 2 symbols a round: 5 errors in a row
    report = reports[-1]
    assert not report.ok and "fora do ar" in report.data_errors[0]
    assert robot.robot.switch.level is KillLevel.BLOCK_NEW


def test_cli_start_and_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    run = CliRunner()
    missing = run.invoke(cli.app, ["paper", "status"])
    assert missing.exit_code == 1 and "não iniciado" in missing.output
    no_tick = run.invoke(cli.app, ["paper", "rodada"])
    assert no_tick.exit_code == 1 and "iniciar" in no_tick.output
    started = run.invoke(cli.app, ["paper", "iniciar"])
    assert started.exit_code == 0 and "Treino iniciado" in started.output
    again = run.invoke(cli.app, ["paper", "iniciar"])
    assert "já tinha começado" in again.output
    empty = run.invoke(cli.app, ["paper", "status"])
    assert empty.exit_code == 0 and "nenhuma rodada" in empty.output
    status = {
        "updated": "2026-12-15T12:05:00+00:00",
        "ok": True,
        "days_running": ["2026-12-15"],
        "strategies": [
            {
                "key": "m1",
                "equity": "4012.5",
                "capital": "4000",
                "positions": {"BINANCE:BTCUSDT": "0.01"},
                "trades": 0,
            }
        ],
        "problems": [],
    }
    (session_dir(tmp_path) / STATUS_FILE).write_text(json.dumps(status))
    shown = run.invoke(cli.app, ["paper", "status"])
    assert shown.exit_code == 0 and "1 de 14" in shown.output and "BTCUSDT 0.01" in shown.output


def test_session_dates_are_utc(tmp_path: Path) -> None:
    session, _ = start_session(
        tmp_path, SimulatedClock(datetime.fromisoformat("2026-12-15T12:34:56+00:00"))
    )
    assert session.start.isoformat() == "2026-12-15T12:00:00+00:00"
