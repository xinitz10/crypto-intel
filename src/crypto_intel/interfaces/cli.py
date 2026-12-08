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
from crypto_intel.data.ingest.binance_vision import (
    EXCHANGE,
    DatasetSummary,
    IngestReport,
    ingest_funding,
    ingest_klines,
    ingest_metrics,
    load_bars,
    load_funding,
    load_metrics,
    summarize_bars,
    summarize_funding,
    summarize_metrics,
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


def _print_report(report: IngestReport) -> None:
    typer.echo(f"Ativo: {report.instrument}  Dados: {report.dataset}")
    typer.echo(f"Arquivos pedidos: {report.files_requested}")
    typer.echo(f"Baixados agora (checksum conferido): {report.files_downloaded}")
    typer.echo(f"Já existiam (iguais): {report.files_already_present}")
    if report.months_from_daily:
        typer.echo(
            "Meses montados com arquivos diários (mensal ainda não publicado): "
            + ", ".join(report.months_from_daily)
        )
    if report.missing:
        shown = ", ".join(report.missing[:10])
        extra = f" (+{len(report.missing) - 10})" if len(report.missing) > 10 else ""
        typer.echo(f"Não publicados na Binance: {shown}{extra}")
    typer.echo(f"Linhas normalizadas: {report.rows_written}")


def _print_summary(title: str, summary: DatasetSummary) -> None:
    if summary.rows == 0:
        typer.echo(f"Nada guardado para {title}.")
        raise typer.Exit(code=1)
    typer.echo(title)
    typer.echo(f"Linhas: {summary.rows}")
    typer.echo(f"Primeiro: {summary.first}")
    typer.echo(f"Último:   {summary.last}")
    typer.echo(f"Lacunas: {summary.gaps} (pontos faltando: {summary.missing_points})")


START = typer.Option(..., help="Primeiro mês, formato AAAA-MM")
END = typer.Option(..., help="Último mês, formato AAAA-MM")


def _setup(job: str, symbol: str) -> None:
    configure_logging()
    bind_correlation_id(job=job, symbol=symbol.upper())


@data_app.command("download")
def data_download(
    symbol: str, interval: BarInterval = BarInterval.H1, start: str = START, end: str = END
) -> None:
    """Candles spot: arquivos mensais (ou diários no mês corrente), checksum e normalização."""
    _setup("data_download", symbol)
    _print_report(
        ingest_klines(
            BinanceVisionClient(),
            SystemClock(),
            symbol=symbol,
            interval=interval,
            start=_parse_month(start),
            end=_parse_month(end),
        )
    )


@data_app.command("funding")
def data_funding(symbol: str, start: str = START, end: str = END) -> None:
    """Funding dos perpétuos USD-M (só para análise)."""
    _setup("data_funding", symbol)
    _print_report(
        ingest_funding(
            BinanceVisionClient(),
            SystemClock(),
            symbol=symbol,
            start=_parse_month(start),
            end=_parse_month(end),
        )
    )


@data_app.command("metrics")
def data_metrics(symbol: str, start: str = START, end: str = END) -> None:
    """Open interest e long/short dos perpétuos USD-M, a cada 5 min (só para análise)."""
    _setup("data_metrics", symbol)
    _print_report(
        ingest_metrics(
            BinanceVisionClient(),
            SystemClock(),
            symbol=symbol,
            start=_parse_month(start),
            end=_parse_month(end),
        )
    )


@data_app.command("summary")
def data_summary(
    symbol: str,
    interval: BarInterval = BarInterval.H1,
    dataset: str = typer.Option("bars", help="bars | funding | metrics"),
) -> None:
    """Resume os dados guardados: quantidade, período e lacunas."""
    if dataset == "bars":
        inst = instrument_id(EXCHANGE, symbol)
        summary = summarize_bars(load_bars(inst, interval), interval)
        _print_summary(f"Ativo: {inst}  Candles {interval.value}", summary)
    elif dataset == "funding":
        _print_summary(f"Funding USD-M: {symbol.upper()}", summarize_funding(load_funding(symbol)))
    elif dataset == "metrics":
        _print_summary(
            f"Métricas USD-M 5m: {symbol.upper()}", summarize_metrics(load_metrics(symbol))
        )
    else:
        raise typer.BadParameter("use bars, funding ou metrics", param_hint="--dataset")
