"""Command-line interface (``ci``)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import typer

from crypto_intel import __version__
from crypto_intel.core.clock import SystemClock
from crypto_intel.core.config import config_hash, load_config
from crypto_intel.core.logging import bind_correlation_id, configure_logging, get_logger
from crypto_intel.core.market import BarInterval, instrument_id
from crypto_intel.data.connectors.binance_vision import BinanceVisionClient
from crypto_intel.data.ingest.klines import (
    EXCHANGE,
    ingest_monthly_klines,
    load_bars,
    summarize_bars,
)

app = typer.Typer(help="crypto-intel: inteligência de mercado e trading quantitativo.")
config_app = typer.Typer(help="Configuração do projeto.")
app.add_typer(config_app, name="config")
data_app = typer.Typer(help="Dados de mercado.")
app.add_typer(data_app, name="data")

DEFAULT_CONFIG = Path("configs/base.yaml")


@app.command()
def version() -> None:
    """Mostra a versão."""
    typer.echo(__version__)


@config_app.command("check")
def config_check(path: Path = DEFAULT_CONFIG) -> None:
    """Valida a configuração e imprime o config_hash."""
    configure_logging()
    bind_correlation_id()
    cfg = load_config(path)
    get_logger("cli").info(
        "config_valid",
        path=str(path),
        config_hash=config_hash(cfg),
        capital=str(cfg.capital.capital_inicial_alocado),
        ai_enabled=cfg.ia.habilitada,
    )


def _parse_month(value: str) -> date:
    try:
        year, month = value.split("-")
        return date(int(year), int(month), 1)
    except ValueError as exc:
        raise typer.BadParameter(f"use o formato AAAA-MM (recebi {value!r})") from exc


@data_app.command("download")
def data_download(
    symbol: str,
    interval: BarInterval = BarInterval.H1,
    start: str = typer.Option(..., help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option(..., help="Último mês, formato AAAA-MM"),
) -> None:
    """Baixa candles mensais do data.binance.vision, confere o checksum e normaliza."""
    configure_logging()
    bind_correlation_id(job="data_download", symbol=symbol.upper())
    report = ingest_monthly_klines(
        BinanceVisionClient(),
        SystemClock(),
        symbol=symbol,
        interval=interval,
        start=_parse_month(start),
        end=_parse_month(end),
    )
    typer.echo(f"Ativo: {report.instrument}  Intervalo: {report.interval.value}")
    typer.echo(f"Meses pedidos: {report.months_requested}")
    typer.echo(f"Baixados agora (checksum conferido): {report.months_downloaded}")
    typer.echo(f"Já existiam (iguais): {report.months_already_present}")
    if report.months_missing:
        typer.echo(f"Não publicados na Binance: {', '.join(report.months_missing)}")
    typer.echo(f"Candles normalizados: {report.bars_written}")


@data_app.command("summary")
def data_summary(symbol: str, interval: BarInterval = BarInterval.H1) -> None:
    """Resume os candles guardados: quantidade, período e lacunas."""
    inst = instrument_id(EXCHANGE, symbol)
    summary = summarize_bars(load_bars(inst, interval), interval)
    if summary.rows == 0:
        typer.echo(f"Nenhum candle guardado para {inst} {interval.value}.")
        raise typer.Exit(code=1)
    typer.echo(f"Ativo: {inst}  Intervalo: {interval.value}")
    typer.echo(f"Candles: {summary.rows}")
    typer.echo(f"Primeiro: {summary.first_open_time}")
    typer.echo(f"Último:   {summary.last_open_time}")
    typer.echo(f"Lacunas: {summary.gaps} (candles faltando: {summary.missing_bars})")
