"""``ci kill``: the emergency stop at the computer (F4.02)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import typer

from crypto_intel.core.clock import SystemClock
from crypto_intel.core.logging import bind_correlation_id, configure_logging, get_logger
from crypto_intel.data.storage import data_dir
from crypto_intel.interfaces.kill_drill import run_drill
from crypto_intel.interfaces.telegram_commands import PIN_ENV, hash_pin
from crypto_intel.risk.kill_switch import LEVEL_NAMES, KillLevel, KillSwitch, KillSwitchError

BRT = ZoneInfo("America/Sao_Paulo")
kill_app = typer.Typer(help="Botão de emergência (kill switch): parar o robô na hora.")


def state_dir() -> Path:
    return data_dir() / "state"


def _switch() -> KillSwitch:
    return KillSwitch(state_dir(), SystemClock())


def _local(ts: datetime | None) -> str:
    return ts.astimezone(BRT).strftime("%d/%m/%Y %H:%M:%S") if ts else "-"


@kill_app.command("status")
def kill_status() -> None:
    """Mostra o nível atual e os últimos acionamentos."""
    switch = _switch()
    st = switch.state
    typer.echo(f"Nível: {int(st.level)} - {st.level.label}")
    if st.level is not KillLevel.NORMAL or st.since:
        typer.echo(f"Desde: {_local(st.since)} (Brasília)  origem: {st.source}")
        typer.echo(f"Motivo: {st.reason}")
    history = switch.history()[-5:]
    if history:
        typer.echo("Últimos registros:")
        for r in history:
            when = _local(datetime.fromisoformat(r["time"]))
            typer.echo(f"  {when}  {r['action']}  {r['level_name']}  {r['source']}  {r['reason']}")


@kill_app.command("acionar")
def kill_trigger(
    nivel: str = typer.Option(..., help="bloquear, cancelar ou zerar"),
    motivo: str = typer.Option(..., help="Por que está acionando"),
) -> None:
    """Aciona o botão de emergência (só sobe o nível; para voltar use reset)."""
    configure_logging()
    bind_correlation_id(job="kill_switch")
    level = LEVEL_NAMES.get(nivel.lower())
    if level is None:
        typer.echo("ERRO: nível deve ser bloquear, cancelar ou zerar.")
        raise typer.Exit(code=1)
    switch = _switch()
    before = switch.level
    state = switch.trigger(level, motivo, "cli")
    get_logger("kill_switch").warning(
        "kill_switch_trigger", level=state.level.name, before=before.name, reason=motivo
    )
    if state.level == before:
        typer.echo(f"Já estava em '{before.label}' ou acima. Nada mudou.")
        return
    typer.echo(f"BOTÃO ACIONADO: {state.level.label}.")
    typer.echo("O robô em execução aplica no próximo ciclo. Para voltar ao normal: ci kill reset")


@kill_app.command("reset")
def kill_reset(
    motivo: str = typer.Option(..., help="Por que é seguro voltar a operar"),
    quem: str = typer.Option(..., help="Seu nome"),
    sim: bool = typer.Option(False, "--sim", help="Confirma sem perguntar"),
) -> None:
    """Volta ao normal. Só manual, com nome e motivo."""
    configure_logging()
    bind_correlation_id(job="kill_switch")
    switch = _switch()
    if switch.level is KillLevel.NORMAL:
        typer.echo("Já está normal. Nada a fazer.")
        return
    typer.echo(f"Nível atual: {switch.level.label}. Motivo do acionamento: {switch.state.reason}")
    if not sim and typer.prompt("Digite RESET para voltar a operar") != "RESET":
        typer.echo("Cancelado. Nada mudou.")
        raise typer.Exit(code=1)
    try:
        switch.reset(motivo, quem)
    except KillSwitchError as exc:
        typer.echo(f"ERRO: {exc}")
        raise typer.Exit(code=1) from exc
    get_logger("kill_switch").warning("kill_switch_reset", reason=motivo, operator=quem)
    typer.echo("Voltou ao normal. O reset ficou registrado com seu nome e motivo.")


@kill_app.command("pin")
def kill_pin() -> None:
    """Cria o código do PIN do Telegram (o PIN em si nunca é guardado)."""
    pin = typer.prompt("Escolha um PIN (6 ou mais números)", hide_input=True)
    again = typer.prompt("Repita o PIN", hide_input=True)
    if pin != again:
        typer.echo("Os dois PINs não são iguais. Nada foi criado.")
        raise typer.Exit(code=1)
    try:
        hashed = hash_pin(pin)
    except ValueError as exc:
        typer.echo(f"ERRO: {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo("Cole esta linha no seu arquivo .env (não no chat, não no GitHub):")
    typer.echo(f"{PIN_ENV}={hashed}")


DRILL_DIR = typer.Option(None, help="Onde guardar o relatório (padrão: data/drills)")


@kill_app.command("drill")
def kill_drill(pasta: Path | None = DRILL_DIR) -> None:
    """Ensaio completo do botão de emergência, com posições inventadas. Não toca a exchange."""
    now = SystemClock().now()
    folder = pasta or data_dir() / "drills" / f"kill_switch_{now:%Y%m%d_%H%M%S}"
    result = run_drill(folder, now)
    for s in result.steps:
        mark = "OK    " if s.passed else "FALHOU"
        typer.echo(f"[{mark}] {s.number}. {s.title}")
        typer.echo(f"         {s.detail}")
    typer.echo("")
    typer.echo(f"Relatório: {folder / 'drill.md'}")
    if not result.passed:
        typer.echo("DRILL FALHOU. Não ligue o robô até corrigir.")
        raise typer.Exit(code=1)
    typer.echo(f"DRILL APROVADO: {len(result.steps)} de {len(result.steps)} passos OK.")
