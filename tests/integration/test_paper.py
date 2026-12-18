"""Paper robot (F4.11): replay from a fixed start, resume after a restart, never diverge."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.config import AutoKillConfig, load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import BarInterval, OrderStatus
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.execution.oms import OrderManager
from crypto_intel.interfaces import cli, telegram
from crypto_intel.interfaces.paper import (
    STATUS_FILE,
    PaperRobot,
    PaperStrategy,
    daily_summary,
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


def test_daily_summary_once_per_day(robot: Robot) -> None:
    robot.at(0).tick()
    assert not [n for n in robot.notes if "resumo" in n]  # the first day only starts
    robot.at(0.5).tick()  # same day: still nothing
    assert not [n for n in robot.notes if "resumo" in n]
    robot.at(1).tick()  # first round of a new day: one summary
    robot.at(1.2).tick()
    summaries = [n for n in robot.notes if "resumo do dia" in n]
    assert len(summaries) == 1
    text = summaries[0]
    assert "2 de 14" in text and "m1:" in text and "nível 0" in text
    assert "Critério: 2 de 14 dias contados; falhas graves desde o início: 0;" in text
    assert "Rodadas no dia: 2 (2 ok, 0 com problema)" in text  # the 2 rounds of day 0
    robot.restart()  # a restart never repeats the summary of the same day
    robot.robot.notify = robot.notes.append
    robot.robot.tick()
    assert len([n for n in robot.notes if "resumo do dia" in n]) == 1
    robot.at(2).tick()  # next summary: day 1 only (3 rounds), the sending round counted once
    summaries = [n for n in robot.notes if "resumo do dia" in n]
    assert len(summaries) == 2 and "Rodadas no dia: 3 (3 ok, 0 com problema)" in summaries[1]


def test_failed_summary_is_retried_next_round(robot: Robot) -> None:
    robot.at(0).tick()

    def broken(_: str) -> None:
        raise ConnectionError("sem internet")

    robot.robot.notify = broken
    assert robot.at(1).tick().ok
    robot.robot.notify = robot.notes.append
    robot.at(1.1).tick()
    assert len([n for n in robot.notes if "resumo do dia" in n]) == 1


def test_summary_text_shows_problems_and_emergency_level() -> None:
    status: dict[str, Any] = {
        "days_running": [],
        "kill_level": 2,
        "rounds": {"2026-12-14": {"ok": 5, "problems": 0}, "2026-12-15": {"ok": 3, "problems": 2}},
        "strategies": [
            {"key": "c1", "equity": "3960", "capital": "4000", "positions": {}, "trades": 1}
        ],
        "problems": ["BINANCE:BTCUSDT 4h: vela atrasada"],
    }
    text = daily_summary(status, since="2026-12-15")
    assert "0 de 14" in text and "desde o último resumo: 5 (3 ok, 2 com problema)" in text
    assert "Rodadas no dia: 5 (5 ok" in daily_summary(status, "2026-12-14", "2026-12-15")
    assert "c1: 3960.00 USDT (-1.00%), posições: nenhuma" in text
    assert "nível 2" in text and "vela atrasada" in text


def test_cli_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    run = CliRunner()
    none = run.invoke(cli.app, ["paper", "resumo"])
    assert none.exit_code == 1 and "Ainda não há rodadas" in none.output
    session_dir(tmp_path).mkdir(parents=True)
    status = {"days_running": ["2026-12-15"], "strategies": [], "problems": []}
    (session_dir(tmp_path) / STATUS_FILE).write_text(json.dumps(status))
    shown = run.invoke(cli.app, ["paper", "resumo"])
    assert shown.exit_code == 0 and "1 de 14" in shown.output
    sent: list[str] = []
    monkeypatch.setattr(telegram, "send_alert", sent.append)
    ok = run.invoke(cli.app, ["paper", "resumo", "--enviar"])
    assert ok.exit_code == 0 and "enviado" in ok.output and "1 de 14" in sent[0]

    def unconfigured(_: str) -> None:
        raise telegram.TelegramNotConfiguredError("faltando")

    monkeypatch.setattr(telegram, "send_alert", unconfigured)
    bad = run.invoke(cli.app, ["paper", "resumo", "--enviar"])
    assert bad.exit_code == 1 and "não configurado" in bad.output


def _filled_row(robot: Robot) -> tuple[str, dict[str, Any]]:
    assert robot.journal is not None
    for coid, row in robot.journal.rows.items():
        if row["trade_ids"]:
            return coid, row  # type: ignore[return-value]
    raise AssertionError("no filled order")


def test_phantom_execution_in_the_journal_is_a_divergence(robot: Robot) -> None:
    robot.at(40).tick()
    coid, row = _filled_row(robot)
    row["trade_ids"] = [*row["trade_ids"], "sim-fantasma"]
    report = robot.at(41).tick()
    assert not report.ok and any(coid in d and "recálculo" in d for d in report.divergences)
    status = json.loads((session_dir(robot.root) / STATUS_FILE).read_text())
    assert status["serious_failures"] >= 1
    assert robot.robot.switch.level is KillLevel.CANCEL_OPEN


def test_wrong_quantity_in_the_journal_is_a_divergence(robot: Robot) -> None:
    robot.at(40).tick()
    coid, row = _filled_row(robot)
    row["filled_qty"] = str(D(row["filled_qty"]) / 2)
    report = robot.at(41).tick()
    assert any(coid in d for d in report.divergences)
    assert any(d.startswith("posição em") for d in report.divergences)


def test_clean_journal_passes_the_hourly_check(robot: Robot) -> None:
    for day in (40, 41, 42):
        report = robot.at(day).tick()
        assert report.ok, report.divergences


def test_history_and_final_report(robot: Robot) -> None:
    from crypto_intel.interfaces.paper_report import build_report, load_history  # noqa: PLC0415

    for day in (0, 0.5, 40, 40.5):
        robot.at(day).tick()
    history = load_history(robot.root)
    assert len(history.rounds) == 4 and all(r["ok"] for r in history.rounds)
    assert history.rounds[-1]["equity"]["m1"]
    with (session_dir(robot.root) / "history.jsonl").open("a") as fh:
        fh.write("{quebrada\n")
    session = load_session(robot.root)
    assert session is not None
    text = build_report(robot.root, session, robot.clock.now())
    assert "Rodadas registradas: 4 (4 ok, 0 com problema)" in text
    assert "Linhas do histórico ilegíveis (PC desligado no meio): 1" in text
    assert "Falhas graves (o registro de ordens não bateu com o recálculo): 0" in text
    assert "Períodos sem rodada (robô ou PC desligado): 3" in text  # 3 gaps of 12 h+
    assert "- m1: 4000.00 ->" in text and "Ordens simuladas:" in text
    assert "Critério ainda não atingido: faltam 12 dias contados" in text  # 2 days counted


def test_report_verdicts_and_drawdown() -> None:
    from crypto_intel.interfaces.paper import Session  # noqa: PLC0415
    from crypto_intel.interfaces.paper_report import (  # noqa: PLC0415
        History,
        max_drawdown,
        training_report,
    )

    assert max_drawdown([D(100), D(120), D(90), D(130)]) == D(25)
    start = datetime.fromisoformat("2026-12-15T10:00:00+00:00")
    session = Session(start=start, created=start)
    rounds = [
        {
            "at": (start + timedelta(hours=h)).isoformat(),
            "ok": h != 3,
            "kill_level": 2 if h == 3 else 0,
            "divergences": ["m-x-1: registrada antes, não aparece mais"] if h == 3 else [],
            "data_errors": [],
            "equity": {"c1": "4000"},
            "trades": {"c1": 0},
        }
        for h in range(5)
    ]
    days = {"days_running": [f"2026-12-{d:02d}" for d in range(1, 15)]}
    now = start + timedelta(hours=4, minutes=10)
    bad = training_report(session, days, History(rounds), now)
    assert "Falhas graves (o registro de ordens não bateu com o recálculo): 1" in bad
    assert "Nível mais alto do botão de emergência: 2" in bad
    assert "houve falha grave" in bad
    for r in rounds:
        r["divergences"], r["ok"], r["kill_level"] = [], True, 0
    early = training_report(session, days, History(rounds), now)  # 14 counted, 4 h real
    assert "14 dias completos só em 29/12 07:00 (Brasília)" in early
    assert "Critério atingido" not in early
    late = [{**r, "equity": {"t1": "2003.06"}} for r in rounds]
    late[0]["at"] = (start + timedelta(hours=6)).isoformat()
    money = {"strategies": [{"key": "t1", "capital": "2000"}]}
    from_capital = training_report(session, money, History(late), now)
    assert "- t1: 2000.00 -> 2003.06 USDT (+0.15%)" in from_capital
    assert "O histórico por rodada começa em" in from_capital
    assert "O histórico por rodada começa em" not in early
    later = start + timedelta(days=14)
    good = training_report(session, days, History(rounds), later)
    assert "Critério atingido: 14 dias sem falha grave" in good
    assert "Períodos sem rodada (robô ou PC desligado): 0" in early
    empty = training_report(session, {}, History(), now)
    assert "Ainda não há rodadas" in empty


def test_cli_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    run = CliRunner()
    assert run.invoke(cli.app, ["paper", "relatorio"]).exit_code == 1
    run.invoke(cli.app, ["paper", "iniciar"])
    out = run.invoke(cli.app, ["paper", "relatorio", "--salvar"])
    assert out.exit_code == 0 and "Ainda não há rodadas" in out.output
    assert (session_dir(tmp_path) / "relatorio.md").is_file()


def test_two_strategies_on_the_same_sleeve_do_not_collide(robot: Robot) -> None:
    from dataclasses import replace  # noqa: PLC0415

    twin = replace(M1, key="m1b", make=lambda: M1Trend(strategy_id="twin-trend"))
    robot.robot.strategies = (M1, twin)  # both MEDIUM sleeve, same coins
    first = robot.at(40).tick()
    assert first.ok, first.divergences
    again = robot.at(41).tick()
    assert again.ok and again.divergences == []
    oms = robot.journal.load() if robot.journal else OrderManager()
    owners = {coid.split("-")[1] for coid in oms.orders}
    assert owners == {"m1trend", "twintren"}


def write_hourly(root: Path, symbol: str, base: float, hours: int) -> None:
    from crypto_intel.data.ingest.live import merge_bars  # noqa: PLC0415
    from crypto_intel.data.normalize.klines import (  # noqa: PLC0415
        normalize_klines,
        raw_klines_frame,
    )

    def ms(t: datetime) -> int:
        return int(t.timestamp() * 1000)

    prices = [base * (1 + 0.02 * ((i % 30) / 15 - 1) ** 2) for i in range(hours + 1)]
    rows: list[list[object]] = []
    for i in range(hours):
        t = START + timedelta(hours=i)
        p, nxt = prices[i], prices[i + 1]
        rows.append(
            [
                ms(t),
                f"{p:.2f}",
                f"{max(p, nxt) * 1.002:.2f}",
                f"{min(p, nxt) * 0.998:.2f}",
                f"{nxt:.2f}",
                "100",
                ms(t + timedelta(hours=1)) - 1,
                "9000000",
                9,
                "1",
                "1",
                "0",
            ]
        )
    bars = normalize_klines(
        raw_klines_frame(rows),
        source="test",
        instrument_id=f"BINANCE:{symbol}",
        interval=BarInterval.H1,
        ingest_time=START,
    )
    merge_bars(root, f"BINANCE:{symbol}", BarInterval.H1, bars)


def test_t1_exercises_orders_and_the_hourly_check(tmp_path: Path) -> None:
    from crypto_intel.interfaces.paper_cli import PAPER_STRATEGIES  # noqa: PLC0415

    t1 = next(s for s in PAPER_STRATEGIES if s.key == "t1")
    setup_data(tmp_path)  # symbol rules (and daily bars, unused here)
    for symbol, base in (("BTCUSDT", 40_000.0), ("ETHUSDT", 2_000.0)):
        write_hourly(tmp_path, symbol, base, 24 * 10)
    start = START + timedelta(days=4)
    start_session(tmp_path, SimulatedClock(start))
    r = Robot(tmp_path, MemoryJournal(), [])
    r.clock = SimulatedClock(start + timedelta(days=5, minutes=5))
    r.restart()
    r.robot.strategies = (t1,)
    report = r.robot.tick()
    assert report.ok, report.data_errors + report.divergences
    assert len(report.new_fills) >= 10  # many simulated trades in 5 days
    r.clock.advance_to(start + timedelta(days=5, hours=1, minutes=5))
    again = r.robot.tick()
    assert again.ok and again.divergences == []
    status = json.loads((session_dir(tmp_path) / STATUS_FILE).read_text())
    t1_status = status["strategies"][0]
    assert t1_status["key"] == "t1" and t1_status["trades"] >= 3
