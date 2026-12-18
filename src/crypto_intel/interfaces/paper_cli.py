# APScheduler 3.x ships no type stubs; its calls are wrapped below with explicit types.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
"""``ci paper``: the paper robot (F4.11) at the computer."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import typer

from crypto_intel.core.clock import SystemClock
from crypto_intel.core.config import load_config
from crypto_intel.core.costs import CostModel, load_fee_schedule
from crypto_intel.core.events import BarInterval
from crypto_intel.core.logging import configure_logging
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.ingest.binance_market import latest_symbol_rules
from crypto_intel.data.job_runs import DatabaseNotConfiguredError, conninfo
from crypto_intel.data.storage import data_dir
from crypto_intel.execution.order_journal import PostgresOrderJournal
from crypto_intel.interfaces import telegram
from crypto_intel.interfaces.kill_cli import state_dir
from crypto_intel.interfaces.paper import (
    BANDS_FILE,
    PAUSES_FILE,
    STATUS_FILE,
    PaperRobot,
    PaperStrategy,
    TickReport,
    daily_summary,
    load_session,
    session_dir,
    start_session,
    stress_lines,
)
from crypto_intel.risk.auto_kill import AutoKillMonitor
from crypto_intel.risk.drift import DriftBands, Pauses, save_bands
from crypto_intel.risk.kill_switch import KillSwitch
from crypto_intel.strategies.medium.m1_trend import M1Params, M1Trend
from crypto_intel.strategies.short.c1_breakout import C1Breakout, C1Params
from crypto_intel.strategies.short.t1_exercise import T1Exercise, T1Params

BRT = ZoneInfo("America/Sao_Paulo")
DEFAULT_CONFIG = Path("configs/base.yaml")
DEFAULT_FEES = Path("configs/fees/binance.yaml")
TICK_MINUTE = 5  # 5 minutes after each hour: the 1h/4h/1d candles have closed
# Same capital the backtests use for each sleeve (40% of R$ 10 mil, read as USDT).
SLEEVE_CAPITAL = Decimal(4000)
PAIRS = ("BTCUSDT", "ETHUSDT")

# T1 only exercises the system (it trades often); paper money only, remove when proven.
EXERCISE_CAPITAL = Decimal(2000)

PAPER_STRATEGIES = (
    PaperStrategy("m1", M1Trend, BarInterval.D1, PAIRS, SLEEVE_CAPITAL, M1Params().warmup),
    PaperStrategy("c1", C1Breakout, BarInterval.H4, PAIRS, SLEEVE_CAPITAL, C1Params().warmup),
    PaperStrategy("t1", T1Exercise, BarInterval.H1, PAIRS, EXERCISE_CAPITAL, T1Params().warmup),
)

paper_app = typer.Typer(help="Robô de treino: opera com dinheiro de mentira e dados reais.")


def _journal() -> PostgresOrderJournal | None:
    try:
        journal = PostgresOrderJournal(conninfo(), prefix="paper_")
    except DatabaseNotConfiguredError:
        typer.echo("Banco de dados não configurado: ordens do treino só no arquivo.")
        return None
    try:
        journal.check()
    except psycopg.Error as exc:
        typer.echo(
            f"Banco de dados fora do ar ({type(exc).__name__}). Abra o Docker Desktop e rode:"
            " docker compose up -d postgres"
        )
        raise typer.Exit(code=1) from exc
    return journal


def _notify(text: str) -> None:
    try:
        telegram.send_alert(text)
    except (telegram.TelegramNotConfiguredError, telegram.TelegramError):
        return


def build_robot(download: bool = True) -> PaperRobot:
    clock = SystemClock()
    project = load_config(DEFAULT_CONFIG)
    switch = KillSwitch(state_dir(), clock)
    return PaperRobot(
        root=data_dir(),
        clock=clock,
        market=BinanceMarketClient(),
        switch=switch,
        monitor=AutoKillMonitor(switch, project.kill_switch_automatico, clock, _notify),
        strategies=PAPER_STRATEGIES,
        project=project,
        costs=CostModel(load_fee_schedule(DEFAULT_FEES)),
        rules=latest_symbol_rules(),
        journal=_journal(),
        notify=_notify,
        download=download,
    )


def _print(report: TickReport) -> None:
    when = report.at.astimezone(BRT).strftime("%d/%m %H:%M")
    typer.echo(f"Rodada de {when} (Brasília): {'ok' if report.ok else 'COM PROBLEMAS'}")
    for s in report.statuses:
        change = (s.equity / s.capital - 1) * 100
        pos = ", ".join(f"{k.split(':')[-1]} {v}" for k, v in s.positions.items()) or "nenhuma"
        typer.echo(
            f"  {s.key}: patrimônio {s.equity:.2f} USDT ({change:+.2f}%),"
            f" posições: {pos}, operações fechadas: {s.trades}"
        )
    if report.new_orders or report.new_fills:
        typer.echo(f"  Novas ordens: {report.new_orders}; novas execuções: {len(report.new_fills)}")
    for p in report.data_errors + report.divergences:
        typer.echo(f"  PROBLEMA: {p}")
    if report.kill_level:
        typer.echo(f"  Botão de emergência no nível {report.kill_level}: nada de risco novo.")


@paper_app.command("iniciar")
def paper_start() -> None:
    """Marca o início do treino (uma vez só). Os dias contam a partir daqui."""
    session, created = start_session(data_dir(), SystemClock())
    when = session.start.astimezone(BRT).strftime("%d/%m/%Y %H:%M")
    if created:
        typer.echo(f"Treino iniciado: conta a partir de {when} (Brasília).")
    else:
        typer.echo(f"O treino já tinha começado em {when} (Brasília); nada mudou.")
    typer.echo("Agora rode: uv run ci paper rodar")


@paper_app.command("rodada")
def paper_tick() -> None:
    """Faz uma rodada agora (baixa as velas, roda as estratégias, registra)."""
    configure_logging()
    if load_session(data_dir()) is None:
        typer.echo("Treino não iniciado. Rode antes: uv run ci paper iniciar")
        raise typer.Exit(code=1)
    report = build_robot().tick()
    _print(report)
    if not report.ok:
        raise typer.Exit(code=2)


PAPER_MISFIRE_GRACE = 300  # seconds a late hourly round may still run


@paper_app.command("rodar")
def paper_run() -> None:
    """Deixa o treino rodando: uma rodada agora e depois de hora em hora (aos 5 minutos)."""
    from apscheduler.schedulers.blocking import BlockingScheduler  # noqa: PLC0415
    from apscheduler.triggers.cron import CronTrigger  # noqa: PLC0415

    configure_logging()
    if load_session(data_dir()) is None:
        typer.echo("Treino não iniciado. Rode antes: uv run ci paper iniciar")
        raise typer.Exit(code=1)
    robot = build_robot()

    def job() -> None:
        try:
            _print(robot.tick())
        except Exception as exc:  # one bad round never stops the robot
            typer.echo(f"Rodada falhou: {type(exc).__name__}: {exc}")
            _notify(f"⚠️ Treino: uma rodada falhou ({type(exc).__name__}). Vou tentar de novo.")

    job()  # catch up right away (PC was off? the replay recovers everything)
    sched: Any = BlockingScheduler(timezone="UTC")
    sched.add_job(
        job,
        CronTrigger(minute=TICK_MINUTE, timezone="UTC"),
        max_instances=1,
        # a clock correction of a few seconds made APScheduler drop the 18/12 08:05 round
        # (default grace: 1 s); the replay gives the same result a few minutes late
        misfire_grace_time=PAPER_MISFIRE_GRACE,
        coalesce=True,
    )
    typer.echo("Treino rodando. Próxima rodada aos 5 minutos de cada hora. Ctrl+C para parar.")
    try:
        sched.start()
    except (KeyboardInterrupt, SystemExit):
        typer.echo("Treino parado. Para continuar de onde parou: uv run ci paper rodar")


@paper_app.command("status")
def paper_status() -> None:
    """Mostra como está o treino (sem baixar nada)."""
    path = session_dir(data_dir()) / STATUS_FILE
    session = load_session(data_dir())
    if session is None:
        typer.echo("Treino não iniciado. Rode: uv run ci paper iniciar")
        raise typer.Exit(code=1)
    if not path.is_file():
        typer.echo("Treino iniciado, mas nenhuma rodada ainda. Rode: uv run ci paper rodar")
        return
    st: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    days = st.get("days_running", [])
    typer.echo(f"Início: {session.start.astimezone(BRT):%d/%m/%Y %H:%M} (Brasília)")
    typer.echo(f"Dias com o robô rodando sem problema: {len(days)} de 14")
    typer.echo(f"Última rodada: {st['updated']} ({'ok' if st['ok'] else 'com problemas'})")
    for s in st.get("strategies", []):
        pos = ", ".join(f"{k.split(':')[-1]} {v}" for k, v in s["positions"].items()) or "nenhuma"
        typer.echo(
            f"  {s['key']}: patrimônio {Decimal(s['equity']):.2f} USDT"
            f" (começou com {s['capital']}), posições: {pos}, operações fechadas: {s['trades']}"
        )
        if s.get("paused"):
            typer.echo(f"    PAUSADA pelo monitor de desvio: {'; '.join(s['paused'])}")
    for p in st.get("problems", []):
        typer.echo(f"  PROBLEMA: {p}")
    for line in stress_lines(st):
        typer.echo(line)


@paper_app.command("resumo")
def paper_summary(
    enviar: bool = typer.Option(False, "--enviar", help="Também manda para o Telegram."),
) -> None:
    """Mostra o resumo do treino (o mesmo que chega no Telegram todo dia às 21h)."""
    path = session_dir(data_dir()) / STATUS_FILE
    if not path.is_file():
        typer.echo("Ainda não há rodadas. Rode: uv run ci paper rodar")
        raise typer.Exit(code=1)
    status: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    text = daily_summary(status, since=status.get("last_summary"))
    typer.echo(text)
    if enviar:
        try:
            telegram.send_alert(text)
        except telegram.TelegramNotConfiguredError:
            typer.echo("Telegram não configurado no .env: nada enviado.")
            raise typer.Exit(code=1) from None
        except telegram.TelegramError as exc:
            typer.echo(f"Telegram recusou a mensagem ({type(exc).__name__}).")
            raise typer.Exit(code=1) from exc
        typer.echo("Resumo enviado ao Telegram.")


@paper_app.command("relatorio")
def paper_report(
    salvar: bool = typer.Option(False, "--salvar", help="Também grava em data/paper/relatorio.md."),
) -> None:
    """Relatório do treino: dias contados, falhas, períodos parados e resultado das estratégias."""
    from crypto_intel.interfaces.paper_report import build_report  # noqa: PLC0415

    session = load_session(data_dir())
    if session is None:
        typer.echo("Treino não iniciado. Rode: uv run ci paper iniciar")
        raise typer.Exit(code=1)
    text = build_report(data_dir(), session, SystemClock().now())
    typer.echo(text)
    if salvar:
        path = session_dir(data_dir()) / "relatorio.md"
        path.write_text(text + "\n", encoding="utf-8")
        typer.echo(f"\nRelatório gravado em {path}")


@paper_app.command("faixas")
def paper_bands(
    baixar: bool = typer.Option(True, "--baixar/--sem-baixar", help="Baixa as velas que faltam."),
) -> None:
    """Calcula as faixas do monitor de desvio (backtest do ano antes do início do treino)."""
    session = load_session(data_dir())
    if session is None:
        typer.echo("Treino não iniciado. Rode: uv run ci paper iniciar")
        raise typer.Exit(code=1)
    robot = build_robot(download=False)
    bands: dict[str, DriftBands] = {}
    for strat in robot.strategies:
        if baixar:
            for err in robot.fetch_history(strat, session):
                typer.echo(f"  {strat.key}: falha ao baixar {err}")
        got = robot.history_bands(strat, session)
        if isinstance(got, str):
            typer.echo(f"{strat.key}: sem faixas ({got}); o monitor não vigia esta estratégia.")
            continue
        bands[strat.key] = got
        typer.echo(
            f"{strat.key}: queda máxima {got.max_drawdown * 100:.1f}%, perdas seguidas"
            f" {got.max_losing_streak}, operações por dia {got.max_trades_per_day:.1f}"
        )
    if not bands:
        typer.echo("Nenhuma faixa calculada: nada gravado.")
        raise typer.Exit(code=1)
    path = session_dir(data_dir()) / BANDS_FILE
    save_bands(path, bands)
    typer.echo(f"Faixas gravadas em {path}. Valem a partir da próxima rodada.")


@paper_app.command("retomar")
def paper_resume(
    estrategia: str = typer.Argument(..., help="Nome da estratégia pausada (ex.: t1)."),
) -> None:
    """Tira a pausa do monitor de desvio. O monitor volta a medir a partir de agora."""
    keys = [s.key for s in PAPER_STRATEGIES]
    if estrategia not in keys:
        typer.echo(f"Estratégia desconhecida: {estrategia}. Opções: {', '.join(keys)}")
        raise typer.Exit(code=1)
    pauses = Pauses(session_dir(data_dir()) / PAUSES_FILE)
    if not pauses.resume(estrategia, SystemClock().now()):
        typer.echo(f"{estrategia} não está pausada: nada a fazer.")
        return
    typer.echo(f"{estrategia} retomada: volta a abrir operações a partir da próxima rodada.")
