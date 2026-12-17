"""Command-line interface (``ci``)."""

from __future__ import annotations

import asyncio
import itertools
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import httpx
import polars as pl
import psycopg
import typer

from crypto_intel import __version__
from crypto_intel.backtest.benchmarks import (
    Benchmark,
    BenchmarkResult,
    instruments_for,
    run_benchmark,
)
from crypto_intel.backtest.demo import DemoTrade, run_buy_and_hold
from crypto_intel.backtest.event_data import EVENTS, EventDataError, event_indices
from crypto_intel.backtest.event_loop import EventLoop
from crypto_intel.backtest.events import MIN_EVENTS as EVENT_MIN
from crypto_intel.backtest.events import study as event_study
from crypto_intel.backtest.factor_data import FACTORS, FactorDataError, factor_points
from crypto_intel.backtest.factors import MAX_AGE as FACTOR_MAX_AGE
from crypto_intel.backtest.factors import analyze as analyze_factor
from crypto_intel.backtest.factors import as_of as factor_as_of
from crypto_intel.backtest.l1_core import L1Params, L1Run, run_l1, run_monthly
from crypto_intel.backtest.l2_dca import L2Params, L2Result, run_l2
from crypto_intel.backtest.leadlag import lead_lag
from crypto_intel.backtest.leakage import (
    LeakResult,
    Trace,
    check_no_lookahead,
    spread_cutoffs,
)
from crypto_intel.backtest.macro import StoredMacro
from crypto_intel.backtest.migrations import migrations_for
from crypto_intel.backtest.positioning import StoredPositioning
from crypto_intel.backtest.screening import ScreenResult, m1_parity, screen_m1, screen_matrix
from crypto_intel.backtest.strategy_runner import Migration, StrategyResult, run_strategy
from crypto_intel.backtest.universe_basket import equal_basket
from crypto_intel.backtest.validation import (
    block_bootstrap,
    deflated_sharpe,
    moments,
    pbo,
    probabilistic_sharpe,
    walk_forward_select,
)
from crypto_intel.core.clock import SimulatedClock, SystemClock
from crypto_intel.core.config import config_hash, load_config
from crypto_intel.core.costs import CostModel, cost_to_risk, load_fee_schedule
from crypto_intel.core.events import (
    Bar,
    Direction,
    Event,
    Fill,
    OrderSide,
    Signal,
    SleeveId,
    TargetPosition,
)
from crypto_intel.core.ledger import Ledger
from crypto_intel.core.logging import bind_correlation_id, configure_logging, get_logger
from crypto_intel.core.market import BarInterval, instrument_id
from crypto_intel.core.symbol_rules import SymbolRules, for_history
from crypto_intel.data.connectors.alternative_me import ATTRIBUTION, AlternativeMeClient
from crypto_intel.data.connectors.binance_futures import BinanceFuturesClient
from crypto_intel.data.connectors.binance_market import BinanceBannedError, BinanceMarketClient
from crypto_intel.data.connectors.binance_vision import BinanceVisionClient
from crypto_intel.data.connectors.binance_vision_listing import BinanceVisionLister
from crypto_intel.data.connectors.coinmetrics import ATTRIBUTION as COINMETRICS_ATTRIBUTION
from crypto_intel.data.connectors.coinmetrics import CoinMetricsClient
from crypto_intel.data.connectors.defillama import ATTRIBUTION as DEFILLAMA_ATTRIBUTION
from crypto_intel.data.connectors.defillama import DefiLlamaClient
from crypto_intel.data.connectors.kraken import KrakenClient
from crypto_intel.data.cost_calibration import calibrate, pt
from crypto_intel.data.ingest.binance_market import (
    latest_symbol_rules,
    median_liquidity,
    snapshot_symbol_rules,
)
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
from crypto_intel.data.ingest.liquidity import StablecoinShrankError, ingest_stablecoin_supply
from crypto_intel.data.ingest.live import run_live
from crypto_intel.data.ingest.onchain import OnchainShrankError, ingest_onchain
from crypto_intel.data.ingest.positioning import ingest_positioning
from crypto_intel.data.ingest.sentiment import FearGreedShrankError, ingest_fear_greed
from crypto_intel.data.ingest.short_history import (
    DATASETS,
    ShortHistoryRecorder,
    backfill_periods,
    coverage,
    next_slot,
    recorded_since,
    recording_gaps,
    run_recorder,
    saved_until,
)
from crypto_intel.data.ingest.universe import (
    UniverseBuildError,
    build_universe,
    ingest_universe_bars,
    load_daily_bars,
    load_exclusions,
    load_universe_history,
    universe_symbols,
)
from crypto_intel.data.job_runs import (
    DatabaseNotConfiguredError,
    PostgresJobRuns,
    conninfo,
    run_recorded,
)
from crypto_intel.data.normalize.klines import find_gaps
from crypto_intel.data.normalize.liquidity import StablecoinFormatError
from crypto_intel.data.normalize.onchain import OnchainFormatError
from crypto_intel.data.normalize.sentiment import FearGreedFormatError
from crypto_intel.data.quality_report import build_quality_report
from crypto_intel.data.raw_archive import pack_closed_days
from crypto_intel.data.sources import HistoricalBarSource, MissingDataError
from crypto_intel.data.storage import atomic_write, data_dir
from crypto_intel.data.universe import (
    RenameCheck,
    check_renames,
    live_check,
    load_universe_config,
    suggest_renames,
)
from crypto_intel.execution.adapters.binance_testnet import (
    BinanceTestnetClient,
    BinanceTestnetNotConfiguredError,
    load_credentials,
)
from crypto_intel.execution.order_journal import PostgresOrderJournal
from crypto_intel.features.engine import FEATURES, FeatureEngine, FeatureRow
from crypto_intel.intelligence.anomalies import (
    PEG_SPIKE,
    Anomaly,
    peg_anomalies,
    price_volume_anomalies,
)
from crypto_intel.intelligence.anomalies import WINDOW as ANOMALY_WINDOW
from crypto_intel.intelligence.anomalies import Level as AnomalyLevel
from crypto_intel.intelligence.anomalies import episodes as anomaly_episodes
from crypto_intel.intelligence.regimes import RegimeRow, regime_rows, spells, transition_matrix
from crypto_intel.intelligence.scores import DimensionScore, ScoreParams, ScoreRow, score_rows
from crypto_intel.intelligence.snapshot import (
    MarketStateSnapshot,
    SnapshotMismatchError,
    build_snapshot,
    save_snapshot,
    snapshot_path,
    with_chain,
)
from crypto_intel.interfaces import telegram
from crypto_intel.interfaces.fiscal_cli import fiscal_app
from crypto_intel.interfaces.kill_cli import kill_app
from crypto_intel.interfaces.paper_cli import paper_app
from crypto_intel.interfaces.telegram import TelegramBot
from crypto_intel.portfolio.sizing import SizingConfig, SizingError, size_signal
from crypto_intel.reporting.daily import DISPLAY_TZ
from crypto_intel.reporting.external_features import attach_external
from crypto_intel.reporting.html_report import (
    Fingerprints,
    Report,
    data_hash,
    git_commit,
    write_report,
)
from crypto_intel.reporting.metrics import (
    EquityMetrics,
    EquityPoint,
    beta_correlation,
    daily_points,
    equity_metrics,
    investor_cashflows,
    monthly_returns,
    period_returns,
    trade_metrics,
    xirr,
    years_between,
)
from crypto_intel.reporting.registry import Entry, RegistryError, repeats, trial_counts
from crypto_intel.reporting.registry import attempts as registry_attempts
from crypto_intel.reporting.registry import metric as registry_metric
from crypto_intel.reporting.registry import record as record_run
from crypto_intel.reporting.registry import verify as verify_registry
from crypto_intel.reporting.summary import equity_lines, monthly_table, trade_lines
from crypto_intel.risk.depeg import (
    PegLevel,
    assess_peg,
    book_mid,
    kraken_mid,
    llama_prices,
    quotes_from,
)
from crypto_intel.risk.engine import RiskEngine, RiskLimits, RiskState
from crypto_intel.strategies.base import Strategy
from crypto_intel.strategies.medium.m1_trend import M1Params, M1Trend
from crypto_intel.strategies.medium.m2_momentum import M2Momentum, M2Params, UniverseMonth
from crypto_intel.strategies.medium.m3_relative import M3Params, M3Relative
from crypto_intel.strategies.medium.m4_squeeze import M4Params, M4Squeeze
from crypto_intel.strategies.medium.m5_liquidity import M5Liquidity, M5Params
from crypto_intel.strategies.short.c1_breakout import C1Breakout, C1Params
from crypto_intel.strategies.short.c2_reversion import C2Params, C2Reversion

app = typer.Typer(help="crypto-intel: inteligência de mercado e trading quantitativo.")
config_app = typer.Typer(help="Configuração do projeto.")
app.add_typer(config_app, name="config")
data_app = typer.Typer(help="Dados de mercado.")
app.add_typer(data_app, name="data")
universe_app = typer.Typer(help="Universo de ativos acompanhados (até 15).")
app.add_typer(universe_app, name="universe")
backtest_app = typer.Typer(help="Simulador de estratégias (backtest).")
app.add_typer(backtest_app, name="backtest")
research_app = typer.Typer(help="Pesquisa: triagem rápida e registro de experimentos.")
app.add_typer(research_app, name="research")
DEMO_STRATEGY = "comprar-e-segurar"
report_app = typer.Typer(help="Relatórios automáticos.")
app.add_typer(report_app, name="report")
live_app = typer.Typer(help="Preços ao vivo (WebSocket público da Binance).")
app.add_typer(live_app, name="live")
app.add_typer(kill_app, name="kill")
app.add_typer(paper_app, name="paper")
monitor_app = typer.Typer(help="Monitores de segurança (só leitura, sem ordens).")
app.add_typer(monitor_app, name="monitor")
app.add_typer(fiscal_app, name="fiscal")
testnet_app = typer.Typer(help="Conta de teste da Binance (testnet): dinheiro de mentira.")
app.add_typer(testnet_app, name="testnet")
telegram_app = typer.Typer(help="Alertas no Telegram (bot próprio).")
app.add_typer(telegram_app, name="telegram")

STATUS_JSON = Path("docs/STATUS.json")
DEFAULT_CONFIG = Path("configs/base.yaml")
DEFAULT_UNIVERSE_CONFIG = Path("configs/universe.yaml")
DEFAULT_FEES = Path("configs/fees/binance.yaml")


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


def _period(start: str, end: str) -> tuple[datetime, datetime]:
    """From the first day of ``start`` to the first day after the month ``end``."""
    first, last = _parse_month(start), _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    return t0, datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)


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


@data_app.command("medo-ganancia")
def data_fear_greed() -> None:
    """Índice de Medo e Ganância (Alternative.me), histórico diário inteiro (só análise)."""
    _setup("data_fear_greed", "ALL")
    try:
        report = ingest_fear_greed(AlternativeMeClient(), SystemClock())
    except (FearGreedFormatError, FearGreedShrankError) as exc:
        typer.echo(f"ERRO: {exc}. Nada foi alterado.")
        raise typer.Exit(code=1) from exc
    typer.echo(f"Dias guardados: {report.rows} (de {report.first} a {report.last})")
    typer.echo(f"Dias faltando no meio: {report.gaps}")
    typer.echo("Cada valor só conta como conhecido no fim do seu dia (UTC).")
    typer.echo(f"Resposta original guardada em: {report.raw_file}")
    typer.echo(ATTRIBUTION)


@data_app.command("stablecoins")
def data_stablecoins() -> None:
    """Dinheiro em stablecoins (dólar digital) no mercado, dia a dia (DefiLlama; só análise)."""
    _setup("data_stablecoins", "ALL")
    try:
        report = ingest_stablecoin_supply(DefiLlamaClient(), SystemClock())
    except (StablecoinFormatError, StablecoinShrankError) as exc:
        typer.echo(f"ERRO: {exc}. Nada foi alterado.")
        raise typer.Exit(code=1) from exc
    typer.echo(f"Dias guardados: {report.rows} (de {report.first} a {report.last})")
    if report.last_value is not None:
        typer.echo(
            f"Último dia fechado: US$ {report.last_value / 1e9:.1f} bilhões em stablecoins de dólar"
        )
    typer.echo(f"Dias faltando no meio: {report.gaps}")
    typer.echo(f"Dias antigos que a fonte corrigiu desde o último download: {report.revised}")
    typer.echo("Só entram dias já encerrados; cada valor conta como conhecido no fim do dia (UTC).")
    typer.echo(f"Resposta original guardada em: {report.raw_file}")
    typer.echo(DEFILLAMA_ATTRIBUTION)


@data_app.command("blockchain")
def data_blockchain() -> None:
    """Dados diários da blockchain do BTC e do ETH (Coin Metrics, grátis; só análise)."""
    _setup("data_blockchain", "ALL")
    try:
        report = ingest_onchain(CoinMetricsClient(), SystemClock())
    except (OnchainFormatError, OnchainShrankError) as exc:
        typer.echo(f"ERRO: {exc}. Nada foi alterado.")
        raise typer.Exit(code=1) from exc
    typer.echo(f"Valores guardados: {report.rows}")
    for item in report.assets:
        typer.echo(f"  {item.asset.upper()}: {item.metrics} medidas, de {item.first} a {item.last}")
    typer.echo(f"Valores antigos que a fonte corrigiu desde o último download: {report.revised}")
    typer.echo("Cada valor só conta como conhecido depois que a Coin Metrics termina o dia (UTC).")
    typer.echo(f"Respostas originais guardadas: {len(report.raw_files)} página(s) em")
    if report.raw_files:
        typer.echo(f"  {report.raw_files[0].parent}")
    typer.echo(COINMETRICS_ATTRIBUTION)


@data_app.command("posicionamento")
def data_positioning(
    start: str = typer.Option("2023-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
) -> None:
    """Funding e open interest dos perpétuos das moedas do universo (para a C2; só análise)."""
    _setup("data_positioning", "ALL")
    report = ingest_positioning(
        BinanceVisionLister(),
        BinanceVisionClient(),
        SystemClock(),
        start=_parse_month(start),
        end=_parse_month(end),
    )
    if not report.coins_in_universe:
        typer.echo("Nenhum universo guardado. Rode antes: ci universe build")
        raise typer.Exit(code=1)
    typer.echo(
        f"Moedas que passaram pelo universo: {report.coins_in_universe}; com contrato perpétuo"
        f" (funding e open interest publicados): {len(report.perpetuals)}"
    )
    typer.echo(
        f"Arquivos baixados agora (checksum conferido): {report.files_downloaded}  "
        f"já existiam: {report.files_already_present}  "
        f"não publicados na Binance: {report.files_missing}"
    )
    typer.echo(f"Linhas normalizadas: {report.rows_written:,}")
    if report.failures:
        typer.echo(f"ERRO: {len(report.failures)} contrato(s) não puderam ser baixados:")
        for symbol, reason in sorted(report.failures.items()):
            typer.echo(f"  - {symbol}: {reason}")
        typer.echo("Rode o comando de novo; o que já foi baixado não é baixado outra vez.")
        raise typer.Exit(code=1)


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


def _print_universe_month(month: pl.DataFrame) -> None:
    when = month.item(0, "rebalance_time")
    typer.echo(f"Universo de {when:%Y-%m} (calculado com dados até {when:%Y-%m-%d %H:%M} UTC)")
    header = f"{'#':>3}  {'Ativo':<14} {'Volume diário (mediana 30d)':>28}"
    typer.echo(f"{header}  {'Dias de histórico':>17}")
    for row in month.sort("rank").iter_rows(named=True):
        symbol = str(row["instrument_id"]).split(":", 1)[1]
        adv = f"{row['adv_usdt'] / 1e6:,.1f} mi USDT"
        typer.echo(f"{row['rank']:>3}  {symbol:<14} {adv:>28}  {row['history_days']:>17}")


def _print_rename_checks(checks: list[RenameCheck]) -> None:
    if not checks:
        return
    failed = [c for c in checks if not c.ok]
    typer.echo(
        f"Trocas de nome conferidas com os dados: {len(checks) - len(failed)} de {len(checks)}"
    )
    for c in failed:
        typer.echo(
            f"  ATENÇÃO: {c.rename.old} → {c.rename.new} não bate com os dados "
            f"(último dia {c.old_last_day}, primeiro dia {c.new_first_day}, "
            f"razão {c.implied_ratio})"
        )


@universe_app.command("build")
def universe_build(
    start: str = typer.Option("2023-01", help="Primeiro mês do universo, AAAA-MM"),
    end: str = typer.Option(..., help="Último mês do universo, AAAA-MM"),
    config: Path = DEFAULT_UNIVERSE_CONFIG,
) -> None:
    """Baixa candles diários de todos os pares USDT (inclusive deslistados) e monta o universo."""
    _setup("universe_build", "ALL")
    cfg = load_universe_config(config)
    try:
        report = build_universe(
            BinanceVisionLister(),
            BinanceVisionClient(),
            SystemClock(),
            cfg,
            start=_parse_month(start),
            end=_parse_month(end),
        )
    except UniverseBuildError as exc:
        typer.echo(f"ERRO: {len(exc.failures)} par(es) não puderam ser baixados ou validados.")
        for symbol, reason in sorted(exc.failures.items()):
            typer.echo(f"  - {symbol}: {reason}")
        typer.echo("O universo NÃO foi salvo. Rode o comando de novo; se repetir, me avise.")
        raise typer.Exit(code=1) from exc
    reasons: dict[str, int] = {}
    for exclusion in report.exclusions:
        reasons[exclusion.reason] = reasons.get(exclusion.reason, 0) + 1
    typer.echo(f"Pares {cfg.quote_asset} que já existiram na Binance: {report.symbols_listed}")
    typer.echo(f"Excluídos por regra: {len(report.exclusions)}")
    for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
        typer.echo(f"  - {reason}: {count}")
    typer.echo(f"Candidatos: {report.candidates}")
    typer.echo(
        f"Candidatos com candles desde {cfg.history_start}: {report.symbols_with_data} "
        f"(ainda negociados: {report.active_symbols})"
    )
    typer.echo(
        f"Arquivos baixados agora: {report.files_downloaded}  "
        f"já existiam: {report.files_already_present}"
    )
    history = report.history
    months = history["rebalance_time"].n_unique() if history.height else 0
    typer.echo(f"Meses calculados: {months} de {report.rebalances}")
    _print_rename_checks(report.rename_checks)
    if history.height:
        latest = history.filter(pl.col("rebalance_time") == pl.col("rebalance_time").max())
        typer.echo("")
        _print_universe_month(latest)


@universe_app.command("show")
def universe_show(
    month: str = typer.Option("", help="Mês AAAA-MM (padrão: o mais recente)"),
    exclusions: bool = typer.Option(False, "--exclusions", help="Lista os pares excluídos"),
) -> None:
    """Mostra o universo de um mês (ou os pares excluídos e o motivo)."""
    if exclusions:
        excluded = load_exclusions()
        if excluded.is_empty():
            typer.echo("Nenhuma exclusão guardada. Rode antes: ci universe build")
            raise typer.Exit(code=1)
        for row in excluded.sort("reason", "symbol").iter_rows(named=True):
            typer.echo(f"{row['symbol']:<14} {row['reason']}")
        return
    history = load_universe_history()
    if history.is_empty():
        typer.echo("Nenhum universo guardado. Rode antes: ci universe build")
        raise typer.Exit(code=1)
    if month:
        wanted = _parse_month(month)
        selected = history.filter(
            (pl.col("rebalance_time").dt.year() == wanted.year)
            & (pl.col("rebalance_time").dt.month() == wanted.month)
        )
    else:
        selected = history.filter(pl.col("rebalance_time") == pl.col("rebalance_time").max())
    if selected.is_empty():
        typer.echo(f"Sem universo para {month}.")
        raise typer.Exit(code=1)
    _print_universe_month(selected)


@universe_app.command("renames")
def universe_renames(config: Path = DEFAULT_UNIVERSE_CONFIG) -> None:
    """Confere as trocas de nome configuradas e sugere outras para revisão."""
    cfg = load_universe_config(config)
    symbols = sorted(f"{r.old}{cfg.quote_asset}" for r in cfg.renames) + sorted(
        f"{r.new}{cfg.quote_asset}" for r in cfg.renames
    )
    bars = load_daily_bars(symbols, data_dir())
    for c in check_renames(bars, cfg):
        status = "ok" if c.ok else "NÃO CONFERE"
        typer.echo(
            f"{c.rename.old:>6} → {c.rename.new:<7} razão {c.rename.ratio:>8g}  "
            f"{c.old_last_day} → {c.new_first_day}  {status}"
        )
    candidates = load_daily_bars(_stored_daily_symbols(), data_dir())
    suggestions = suggest_renames(candidates, cfg)
    if suggestions:
        typer.echo("")
        typer.echo("Possíveis trocas de nome NÃO configuradas (precisam de confirmação oficial):")
        for sug in suggestions:
            typer.echo(
                f"  {sug.old} → {sug.new}  {sug.old_last_day} → {sug.new_first_day}  "
                f"razão ≈ {sug.implied_ratio:.4g}"
            )


def _stored_daily_symbols() -> list[str]:
    folder = data_dir() / "normalized" / "bars"
    if not folder.exists():
        return []
    return sorted(
        p.name.split("_", 1)[1] for p in folder.iterdir() if (p / BarInterval.D1.value).exists()
    )


@universe_app.command("check")
def universe_check(
    config: Path = DEFAULT_UNIVERSE_CONFIG,
    samples: int = typer.Option(3, min=1, max=10, help="Quantas medições por ativo"),
    pause: float = typer.Option(5.0, min=0, help="Segundos entre medições"),
) -> None:
    """Confere AO VIVO o universo mais recente: regras de cada par, spread e profundidade."""
    _setup("universe_check", "ALL")
    cfg = load_universe_config(config)
    history = load_universe_history()
    if history.is_empty():
        typer.echo("Nenhum universo guardado. Rode antes: ci universe build")
        raise typer.Exit(code=1)
    latest = history.filter(pl.col("rebalance_time") == pl.col("rebalance_time").max())
    when = latest.item(0, "rebalance_time")
    symbols = [str(i).split(":", 1)[1] for i in latest.sort("rank")["instrument_id"]]
    client = BinanceMarketClient()
    clock = SystemClock()
    rules = {r.symbol: r for r in snapshot_symbol_rules(client, clock)}
    typer.echo(f"Medindo o livro de ofertas {samples} vez(es); leva alguns segundos...")
    liquidity = median_liquidity(
        client,
        clock,
        symbols,
        min_depth_usdt=Decimal(str(cfg.min_depth_usdt_1pct)),
        samples=samples,
        pause_seconds=pause,
    )
    typer.echo(f"Universo de {when:%Y-%m} conferido ao vivo ({len(rules)} pares lidos na Binance)")
    typer.echo(f"{'Ativo':<12} {'Spread':>9} {'Profund. ±1%':>16} {'Ordem mín.':>11}  Resultado")
    approved = 0
    for symbol in symbols:
        rule = rules.get(symbol)
        result = liquidity[symbol]
        snap = result.snapshot
        check = live_check(
            symbol,
            tradable=rule.tradable if rule else None,
            spread_bps=float(snap.spread_bps) if snap else None,
            depth_usdt_1pct=float(snap.depth_1pct) if snap else None,
            error=result.error,
            cfg=cfg,
        )
        approved += check.passes
        spread = "-"
        if snap:
            spread = (
                "<0.01 bps" if snap.spread_bps < Decimal("0.01") else f"{snap.spread_bps:.2f} bps"
            )
        depth = f"{snap.depth_1pct:,.0f}" if snap else "-"
        if snap and snap.truncated:
            depth = f">={depth}"
        minimum = f"{rule.min_notional:g} {rule.quote_asset}" if rule else "-"
        verdict = "aprovado" if check.passes else "REPROVADO: " + "; ".join(check.reasons)
        typer.echo(f"{symbol:<12} {spread:>9} {depth:>16} {minimum:>11}  {verdict}")
    typer.echo(f"Aprovados: {approved} de {len(symbols)}")
    typer.echo(
        "Spread: mediana das medições. '>=' na profundidade: o livro lido não chegou a 1% do "
        "preço, então o valor real é maior."
    )
    if approved < len(symbols):
        raise typer.Exit(code=2)


@universe_app.command("bars")
def universe_bars(
    interval: BarInterval = BarInterval.H1, config: Path = DEFAULT_UNIVERSE_CONFIG
) -> None:
    """Baixa candles (padrão 1h) de todas as moedas que já passaram pelo universo."""
    _setup("universe_bars", "ALL")
    cfg = load_universe_config(config)
    try:
        report = ingest_universe_bars(
            BinanceVisionLister(), BinanceVisionClient(), SystemClock(), cfg, interval=interval
        )
    except UniverseBuildError as exc:
        typer.echo(f"ERRO: {len(exc.failures)} par(es) não puderam ser baixados ou validados.")
        for symbol, reason in sorted(exc.failures.items()):
            typer.echo(f"  - {symbol}: {reason}")
        typer.echo("Rode o comando de novo; se repetir, me avise.")
        raise typer.Exit(code=1) from exc
    if not report.symbols:
        typer.echo("Nenhum universo guardado. Rode antes: ci universe build")
        raise typer.Exit(code=1)
    typer.echo(f"Moedas (inclui nomes antigos): {len(report.symbols)}")
    typer.echo(
        f"Arquivos baixados agora: {report.files_downloaded}  "
        f"já existiam: {report.files_already_present}"
    )
    typer.echo(f"Candles {interval.value} gravados: {report.rows_written:,}")


@data_app.command("quality")
def data_quality(
    interval: BarInterval = BarInterval.H1, config: Path = DEFAULT_UNIVERSE_CONFIG
) -> None:
    """Relatório de qualidade dos candles de todas as moedas do universo."""
    cfg = load_universe_config(config)
    history = load_universe_history()
    if history.is_empty():
        typer.echo("Nenhum universo guardado. Rode antes: ci universe build")
        raise typer.Exit(code=1)
    report = build_quality_report(universe_symbols(history, cfg), SystemClock(), interval=interval)
    if report.symbols == 0:
        typer.echo(f"Nenhum candle de {interval.value}. Rode antes: ci universe bars")
        raise typer.Exit(code=1)
    typer.echo(f"Moedas: {report.symbols}  Candles: {report.candles:,}")
    for check, n in report.issues.group_by("check").len().sort("check").iter_rows():
        typer.echo(f"  - {check}: {n}")
    typer.echo(f"Relatório completo: {report.path}")


@live_app.command("record")
def live_record(
    interval: BarInterval = BarInterval.H1,
    minutes: float = typer.Option(
        0, min=0, help="Por quantos minutos gravar (0 = sem parar; Ctrl+C encerra)"
    ),
    lookback_days: float = typer.Option(3, min=0, help="Quantos dias para trás conferir buracos"),
) -> None:
    """Grava candles fechados ao vivo das moedas do universo atual e conserta buracos."""
    _setup("live_record", "ALL")
    symbols = _universe_symbols()
    duration = timedelta(minutes=minutes) if minutes else None
    how_long = f"por {minutes:g} min" if duration else "sem parar (Ctrl+C para encerrar)"
    typer.echo(f"Gravando candles de {interval.value} de {len(symbols)} moedas {how_long}...")
    try:
        stats = asyncio.run(
            run_live(
                symbols,
                interval=interval,
                client=BinanceMarketClient(),
                clock=SystemClock(),
                duration=duration,
                lookback=timedelta(days=lookback_days),
            )
        )
    except KeyboardInterrupt:
        typer.echo("Encerrado pelo usuário. O que já chegou foi gravado.")
        return
    typer.echo(
        f"Conexões abertas: {stats.connections}  mensagens recebidas: {pt(stats.messages, 0)}"
    )
    typer.echo(f"Candles fechados gravados ao vivo: {pt(stats.closed_bars, 0)}")
    typer.echo(f"Candles que faltavam e foram buscados na API: {pt(stats.repaired_bars, 0)}")
    typer.echo(f"Quedas de conexão: {len(stats.errors)}")
    for error in stats.errors[:5]:
        typer.echo(f"  - {error}")


def _universe_symbols() -> list[str]:
    history = load_universe_history()
    if history.is_empty():
        typer.echo("Nenhum universo guardado. Rode antes: ci universe build")
        raise typer.Exit(code=1)
    latest = history.filter(pl.col("rebalance_time") == pl.col("rebalance_time").max())
    return [str(i).split(":", 1)[1] for i in latest.sort("rank")["instrument_id"]]


@live_app.command("snapshots")
def live_snapshots(
    minutes: float = typer.Option(
        0, min=0, help="Por quantos minutos gravar (0 = sem parar; Ctrl+C encerra)"
    ),
) -> None:
    """Grava a cada minuto o livro de ofertas e dados de futuros que a Binance não guarda."""
    _setup("live_snapshots", "ALL")
    symbols = _universe_symbols()
    recorder = ShortHistoryRecorder(
        BinanceMarketClient(), BinanceFuturesClient(), SystemClock(), symbols
    )
    duration = timedelta(minutes=minutes) if minutes else None
    how_long = f"por {minutes:g} min" if duration else "sem parar (Ctrl+C para encerrar)"
    typer.echo(f"Gravando livro de ofertas e futuros de {len(symbols)} moedas {how_long}...")
    try:
        stats = run_recorder(recorder, duration)
    except KeyboardInterrupt:
        typer.echo("Encerrado pelo usuário. O que já chegou foi gravado.")
        return
    except BinanceBannedError as exc:
        typer.echo(f"PARADO: {exc}. Espere antes de tentar de novo.")
        raise typer.Exit(code=1) from exc
    typer.echo(f"Moedas com contrato perpétuo: {len(recorder.contracts)} de {len(symbols)}")
    for spot, c in recorder.contracts.items():
        if c.symbol != spot:
            base = spot.removesuffix("USDT")
            typer.echo(
                f"  {spot} no futuro é {c.symbol} (1 unidade = {pt(float(c.multiplier), 0)} {base})"
            )
    missing = [s for s in symbols if s not in recorder.contracts]
    if missing:
        typer.echo(f"  sem futuro (só livro de ofertas): {', '.join(missing)}")
    cycles = f"Ciclos: {pt(stats.cycles, 0)}"
    if stats.skipped:
        cycles += (
            f" ({stats.skipped} minutos pulados: um ciclo demorou mais de 1 minuto,"
            " e o livro de ofertas daquele minuto não pode ser recuperado)"
        )
    typer.echo(cycles)
    for name in DATASETS:
        typer.echo(
            f"  {LIVE_NAMES[name]}: {pt(stats.ok[name], 0)} ok, {pt(stats.failed[name], 0)} falhas"
        )
    for error in stats.errors[:5]:
        typer.echo(f"  - {error}")


@live_app.command("compact")
def live_compact() -> None:
    """Compacta os arquivos brutos da gravação (um .tar.gz por dia já encerrado)."""
    today = SystemClock().now().date()
    packed = pack_closed_days(data_dir(), today)
    if not packed:
        typer.echo("Nada para compactar (só dias já encerrados, em UTC, são compactados).")
        return
    before = sum(p.bytes_before for p in packed)
    after = sum(p.bytes_after for p in packed)
    files = sum(p.files for p in packed)
    typer.echo(f"Pastas de dia compactadas: {len(packed)}  arquivos: {pt(files, 0)}")
    typer.echo(
        f"Espaço: {pt(before / 1e6, 1)} MB -> {pt(after / 1e6, 1)} MB"
        f" (economia de {pt((1 - after / before) * 100 if before else 0, 0)}%)"
    )
    typer.echo("Cada arquivo foi conferido byte a byte antes de apagar o original solto.")


LIVE_NAMES = {
    "depth": "livro de ofertas (spot)",
    "mark": "preço de marcação e basis (futuros)",
    "oi": "contratos em aberto (futuros)",
    "taker": "compras x vendas agressivas (futuros)",
    "ls": "contas compradas x vendidas (futuros)",
}


@live_app.command("status")
def live_status(
    hours: float = typer.Option(72, "--horas", min=0.1, help="Janela a conferir, em horas"),
    end_text: str = typer.Option(
        "", "--ate", help="Fim da janela em UTC, AAAA-MM-DDTHH:MM (padrão: agora)"
    ),
    since_text: str = typer.Option(
        "",
        "--desde",
        help="Início da janela em UTC, AAAA-MM-DDTHH:MM (ex.: início da gravação longa)",
    ),
) -> None:
    """Confere se a gravação contínua tem as linhas esperadas (tolerância de 1%)."""
    end = (
        datetime.fromisoformat(end_text).replace(tzinfo=UTC)
        if end_text
        else next_slot(SystemClock().now()) - timedelta(minutes=1)
    )
    saved = saved_until(data_dir())
    if saved is None:
        typer.echo("Nada gravado ainda. Rode antes: ci live snapshots")
        raise typer.Exit(code=1)
    if saved < end:  # rows are written every 15 min: do not count the unsaved minutes
        end = next_slot(saved)
        typer.echo(f"Dados salvos até {saved:%Y-%m-%d %H:%M} UTC (o gravador salva a cada 15 min).")
    start = end - timedelta(hours=hours)
    if since_text:
        start = max(start, datetime.fromisoformat(since_text).replace(tzinfo=UTC))
    first = recorded_since(data_dir())
    if first is not None and first > start:
        start = first.replace(second=0, microsecond=0)
        typer.echo(
            f"A gravação começou em {first:%Y-%m-%d %H:%M} UTC; antes disso não há o que conferir."
        )
    symbols = _universe_symbols()
    n_perp = len(BinanceFuturesClient().perpetuals_for(symbols))
    minutes = round((end - start).total_seconds() / 60)
    span = f"{minutes} min" if minutes < 120 else f"{pt(minutes / 60, 1)} h"
    typer.echo(
        f"Janela: {start:%Y-%m-%d %H:%M} a {end:%Y-%m-%d %H:%M} UTC ({span});"
        f" {len(symbols)} moedas, {n_perp} com futuro"
    )
    ok, full = True, True
    for c in coverage(data_dir(), start, end, len(symbols), n_perp):
        good = c.ratio >= 0.99
        ok &= good
        full &= c.found >= c.expected
        typer.echo(
            f"  {LIVE_NAMES[c.dataset]}: {pt(c.found, 0)} de {pt(c.expected, 0)}"
            f" ({pt(c.ratio * 100, 1)}%) {'ok' if good else 'FALTANDO'}"
        )
    gaps = recording_gaps(data_dir(), start, end)
    if gaps:
        typer.echo("Trechos sem gravação (gravador parado ou PC desligado):")
        for a, b in gaps[:10]:
            span_gap = round((b - a).total_seconds() / 60)
            typer.echo(f"  {a:%Y-%m-%d %H:%M} a {b:%Y-%m-%d %H:%M} UTC ({span_gap} min)")
        if len(gaps) > 10:
            typer.echo(f"  ... e mais {len(gaps) - 10}")
    typer.echo(
        "Obs.: compras x vendas e contas compradas x vendidas podem ser recuperadas depois"
        " (ci live backfill, até 30 dias); livro de ofertas, preço de marcação e contratos"
        " em aberto, não."
    )
    if full:
        typer.echo("Resultado: tudo completo.")
    elif ok:
        typer.echo("Resultado: faltam algumas linhas, mas dentro de 1% do esperado (aprovado).")
    else:
        typer.echo("Resultado: há buracos (falta mais de 1%).")
    if not ok:
        raise typer.Exit(code=1)


@live_app.command("backfill")
def live_backfill(
    hours: float = typer.Option(
        72, "--horas", min=0.1, max=24 * 30, help="Quantas horas para trás"
    ),
) -> None:
    """Busca na API os períodos de 5 min de futuros que a gravação perdeu (até 30 dias)."""
    _setup("live_backfill", "ALL")
    clock = SystemClock()
    end = next_slot(clock.now()) - timedelta(minutes=1)
    start = end - timedelta(hours=hours)
    futures = BinanceFuturesClient()
    symbols = [c.symbol for c in futures.perpetuals_for(_universe_symbols()).values()]
    try:
        added = backfill_periods(futures, clock, symbols, start, end)
    except BinanceBannedError as exc:
        typer.echo(f"PARADO: {exc}. Espere antes de tentar de novo.")
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Períodos de {start:%Y-%m-%d %H:%M} a {end:%Y-%m-%d %H:%M} UTC, {len(symbols)} moedas:"
    )
    for name, n in added.items():
        typer.echo(f"  {LIVE_NAMES[name]}: {n} períodos que faltavam foram buscados")


def _replay_once(source: HistoricalBarSource, start: datetime) -> tuple[int, int, str, datetime]:
    clock = SimulatedClock(start)
    loop = EventLoop(clock)
    early = 0

    def on_bar(event: Event) -> None:
        nonlocal early
        early += clock.now() < event.available_time

    loop.subscribe(Bar, on_bar)
    loop.add_source(source)
    handled = loop.run()
    return handled, early, loop.log_hash(), clock.now()


@backtest_app.command("replay")
def backtest_replay(
    start: str = typer.Option("2023-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", help="Pares separados por vírgula"),
    interval: BarInterval = BarInterval.H1,
) -> None:
    """Reproduz candles guardados no relógio do simulador, duas vezes, e compara."""
    first = _parse_month(start)
    last = _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    t1 = datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)
    insts = [instrument_id(EXCHANGE, s.strip()) for s in symbols.split(",") if s.strip()]
    source = HistoricalBarSource(insts, interval, t0, t1)
    try:
        runs = [_replay_once(source, t0) for _ in range(2)]
    except MissingDataError as exc:
        typer.echo(f"ERRO: {exc}. Rode antes: ci universe bars --interval {interval.value}")
        raise typer.Exit(code=1) from exc
    handled, early, digest, finished = runs[0]
    typer.echo(f"Candles reproduzidos: {handled:,} ({len(insts)} pares, {interval.value})")
    typer.echo(f"Período: {t0:%Y-%m-%d} até {finished:%Y-%m-%d %H:%M} UTC")
    typer.echo(f"Entregues antes da hora: {early}")
    typer.echo(f"Impressão digital, 1ª rodada: {digest[:16]}")
    typer.echo(f"Impressão digital, 2ª rodada: {runs[1][2][:16]}")
    same = all(r[:3] == runs[0][:3] for r in runs)
    typer.echo("Rodadas idênticas: " + ("sim" if same else "NÃO"))
    if early or not same:
        raise typer.Exit(code=2)


def _brl_like(value: Decimal) -> str:
    """12345.678 -> 12.345,68 (separadores pt-BR)."""
    text = f"{value:,.2f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


@backtest_app.command("ledger-demo")
def backtest_ledger_demo(
    symbol: str = typer.Option("BTCUSDT", help="Par a comprar e vender"),
    start: str = typer.Option("2023-01", help="Mês da compra, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Mês da venda, formato AAAA-MM"),
    capital: str = typer.Option("1000", help="Capital em USDT"),
    fee_rate: str = typer.Option(
        "", help="Taxa por operação (0.001 = 0,1%); vazio = taker de configs/fees"
    ),
) -> None:
    """Compra no primeiro candle e vende no último, mostrando a contabilidade."""
    first = _parse_month(start)
    last = _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    t1 = datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)
    inst = instrument_id(EXCHANGE, symbol)
    try:
        bars = list(HistoricalBarSource([inst], BarInterval.D1, t0, t1).events())
    except MissingDataError as exc:
        typer.echo(f"ERRO: {exc}. Rode antes: ci universe build")
        raise typer.Exit(code=1) from exc
    buy_bar, sell_bar = bars[0], bars[-1]
    rate = Decimal(fee_rate) if fee_rate else load_fee_schedule(DEFAULT_FEES).taker
    typer.echo(f"Taxa por operação: {pt(float(rate) * 100, 3)}%")
    ledger = Ledger(SleeveId.MEDIUM)
    ledger.deposit(buy_bar.available_time, "USDT", Decimal(capital))
    qty = (ledger.cash / (buy_bar.close * (1 + rate))).quantize(Decimal("0.00001"), "ROUND_DOWN")
    fills = [
        (OrderSide.BUY, buy_bar, qty),
        (OrderSide.SELL, sell_bar, qty),
    ]
    for i, (side, bar, q) in enumerate(fills):
        ledger.apply_fill(
            Fill(
                event_id=f"demo-{i}",
                event_time=bar.available_time,
                available_time=bar.available_time,
                client_order_id=f"demo-{i}",
                trade_id=str(i),
                sleeve=SleeveId.MEDIUM,
                instrument=inst,
                side=side,
                quantity=q,
                price=bar.close,
                fee=(q * bar.close * rate).quantize(Decimal("0.00000001")),
                fee_asset="USDT",
                is_maker=False,
            )
        )
    typer.echo(
        f"Compra: {qty} {symbol} a {_brl_like(buy_bar.close)} em {buy_bar.open_time:%Y-%m-%d}"
    )
    typer.echo(
        f"Venda:  {qty} {symbol} a {_brl_like(sell_bar.close)} em {sell_bar.open_time:%Y-%m-%d}"
    )
    typer.echo(f"Capital inicial:   {_brl_like(ledger.net_deposits)} USDT")
    typer.echo(f"Caixa final:       {_brl_like(ledger.cash)} USDT")
    typer.echo(f"Taxas pagas:       {_brl_like(ledger.fees_quote)} USDT")
    typer.echo(f"Resultado:         {_brl_like(ledger.realized_pnl)} USDT")
    ok = ledger.reconcile() == {} and ledger.cash - ledger.net_deposits == ledger.realized_pnl
    verdict = "sim" if ok else "NÃO"
    typer.echo(f"Contas fecham (caixa - capital = resultado; diário confere): {verdict}")
    if not ok:
        raise typer.Exit(code=2)


@backtest_app.command("costs")
def backtest_costs(fees: Path = DEFAULT_FEES) -> None:
    """Modelo de custos: taxas, exemplo de custo/risco e calibração com livros reais."""
    schedule = load_fee_schedule(fees)
    typer.echo(
        f"Taxas (configs/fees): maker {pt(float(schedule.maker) * 100, 3)}%  "
        f"taker {pt(float(schedule.taker) * 100, 3)}%"
    )
    model = CostModel(schedule)
    notional, entry, stop = Decimal(1000), Decimal(100), Decimal(95)
    cost = model.round_trip("EXEMPLO", notional).total
    risk = notional / entry * (entry - stop)
    ratio = cost_to_risk(cost, risk)
    typer.echo(
        f"Exemplo: entrar e sair com {pt(float(notional), 0)} USDT, stop 5% abaixo -> "
        f"custo {pt(float(cost))} USDT para um risco de {pt(float(risk))} USDT "
        f"(custo/risco {pt(float(ratio))}; limite 0,20)"
    )
    report = calibrate(SystemClock())
    if report.path is None:
        typer.echo("Nenhum livro de ofertas guardado. Rode antes: ci universe check")
        raise typer.Exit(code=1)
    at_1000 = report.table.filter(pl.col("size_usdt") == 1000.0)
    typer.echo("Compra de 1.000 USDT, custo acima do preço médio (bps):")
    typer.echo(f"{'Ativo':<12} {'Real':>8} {'Modelo':>8} {'Real/modelo':>12}")
    for r in at_1000.iter_rows(named=True):
        real = "-" if r["real_bps"] is None else pt(r["real_bps"])
        ratio_txt = "-" if r["ratio"] is None else pt(r["ratio"])
        typer.echo(f"{r['symbol']:<12} {real:>8} {pt(r['model_bps']):>8} {ratio_txt:>12}")
    over = report.table.filter(pl.col("ratio") > 1)
    typer.echo(
        f"Casos em que o modelo cobrou menos que a realidade: {over.height} de "
        f"{report.table.filter(pl.col('ratio').is_not_null()).height}"
    )
    typer.echo(f"Relatório completo: {report.path}")


@backtest_app.command("sim-demo")
def backtest_sim_demo(
    symbol: str = typer.Option("BTCUSDT", help="Par"),
    start: str = typer.Option("2023-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    interval: BarInterval = BarInterval.H1,
    capital: str = typer.Option("1000", help="Capital em USDT"),
) -> None:
    """Backtest mínimo de ponta a ponta: compra no início e vende no fim, pelo simulador."""
    first = _parse_month(start)
    last = _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    t1 = datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)
    rules = latest_symbol_rules()
    if symbol not in rules:
        typer.echo(f"ERRO: sem regras do par {symbol}. Rode antes: ci universe check")
        raise typer.Exit(code=1)
    source = HistoricalBarSource([instrument_id(EXCHANGE, symbol)], interval, t0, t1)
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    try:
        runs = [
            run_buy_and_hold(source=source, rules=rules, costs=costs, capital=Decimal(capital))
            for _ in range(2)
        ]
    except MissingDataError as exc:
        typer.echo(f"ERRO: {exc}. Rode antes: ci universe bars --interval {interval.value}")
        raise typer.Exit(code=1) from exc
    result = runs[0]
    ledger = result.ledger
    typer.echo(f"Candles: {result.bars:,} ({symbol}, {interval.value})")
    for trade in result.trades:
        label = "Compra" if trade.side is OrderSide.BUY else "Venda "
        avg = trade.average_price
        if avg is None or trade.bar_open is None:
            typer.echo(
                f"{label}: decidida no fechamento do candle de "
                f"{trade.decision_bar_open:%Y-%m-%d %H:%M}, NÃO executada"
            )
            continue
        fill_open = trade.fills[0].event_time - interval.duration
        gap = abs(avg / trade.bar_open - 1) * 10_000
        typer.echo(
            f"{label}: decidida no fechamento do candle de "
            f"{trade.decision_bar_open:%Y-%m-%d %H:%M}, executada na abertura do candle "
            f"seguinte ({fill_open:%Y-%m-%d %H:%M}); {trade.quantity} a {pt(float(avg))} "
            f"(abertura {pt(float(trade.bar_open))}, custo {pt(float(gap))} bps)"
        )
    typer.echo(f"Taxas pagas: {pt(float(ledger.fees_quote))} USDT")
    typer.echo(
        f"Caixa final: {pt(float(ledger.cash))} USDT  (início {pt(float(Decimal(capital)))})"
    )
    typer.echo(f"Resultado:   {pt(float(ledger.realized_pnl))} USDT")
    typer.echo(f"Execuções no próprio candle da decisão: {result.same_bar_fills}")
    typer.echo(f"Ordens recusadas: {len(result.rejections)}")
    same = runs[0].log_hash == runs[1].log_hash and runs[0].ledger.cash == runs[1].ledger.cash
    ok = same and result.same_bar_fills == 0 and ledger.reconcile() == {}
    typer.echo("Duas rodadas idênticas e contas fecham: " + ("sim" if ok else "NÃO"))
    if not ok:
        raise typer.Exit(code=2)


def _close_points(source: HistoricalBarSource) -> list[EquityPoint]:
    frame = source.frame()
    return [
        EquityPoint(t, c)
        for t, c in zip(frame["event_time"].to_list(), frame["close"].to_list(), strict=True)
    ]


def _price_drawdown(points: list[EquityPoint]) -> float:
    peak, worst = points[0].equity, 0.0
    for p in points:
        peak = max(peak, p.equity)
        worst = max(worst, 1 - p.equity / peak)
    return worst


def _independent_check(
    trades: list[DemoTrade], prices: list[EquityPoint], tick_size: Decimal
) -> list[str]:
    lines: list[str] = []
    opens = [t.bar_open for t in trades if t.bar_open is not None]
    if len(opens) == 2:
        exponent = tick_size.normalize().as_tuple().exponent
        decimals = max(2, -exponent if isinstance(exponent, int) else 2)
        move = float(opens[1] / opens[0]) - 1
        lines.append(
            f"Abertura do candle da compra {pt(float(opens[0]), decimals)} ->"
            f" abertura do candle da venda {pt(float(opens[1]), decimals)}: {pt(move * 100, 1)}%"
        )
        lines.append(
            f"Esperado: retorno total perto de 98% disso ({pt(0.98 * move * 100, 1)}%),"
            " um pouco menos por causa das taxas e do slippage."
        )
    lines.append(
        f"Queda máxima do preço no período: {pt(_price_drawdown(prices) * 100, 1)}%"
        " (a da estratégia deve ficar um pouco abaixo: 2% fica em caixa)."
    )
    return lines


def _relative_lines(
    curve: list[EquityPoint], bench_prices: list[EquityPoint], benchmark: str
) -> list[str]:
    mine = daily_points(curve)
    ref = {p.time: p for p in daily_points(bench_prices)}
    common = [p for p in mine if p.time in ref]
    beta, corr = beta_correlation(
        period_returns(common), period_returns([ref[p.time] for p in common])
    )
    money_weighted = xirr(investor_cashflows(curve))
    beta_txt = "n/d" if beta is None else pt(beta)
    corr_txt = "n/d" if corr is None else pt(corr)
    xirr_txt = "n/d" if money_weighted is None else f"{pt(money_weighted * 100, 1)}%"
    return [
        f"Beta ao {benchmark}: {beta_txt}   Correlação: {corr_txt}",
        f"Retorno ponderado pelo dinheiro (XIRR): {xirr_txt}",
    ]


def _bars_bytes(*sources: HistoricalBarSource) -> bytes:
    cols = ["instrument_id", "open_time", "open", "high", "low", "close", "volume"]
    return b"".join(src.frame().select(cols).write_csv().encode() for src in sources)


@backtest_app.command("metrics")
def backtest_metrics(
    symbol: str = typer.Option("BTCUSDT", help="Par"),
    start: str = typer.Option("2023-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    interval: BarInterval = BarInterval.H1,
    capital: str = typer.Option("1000", help="Capital em USDT"),
    benchmark: str = typer.Option("BTCUSDT", help="Par de referência para beta e correlação"),
    report: bool = typer.Option(True, help="Gravar o relatório HTML em data/reports/backtests"),
) -> None:
    """Métricas de desempenho (SPEC 10.3) do backtest mínimo: comprar no início e vender no fim."""
    first = _parse_month(start)
    last = _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    t1 = datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)
    rules = latest_symbol_rules()
    if symbol not in rules:
        typer.echo(f"ERRO: sem regras do par {symbol}. Rode antes: ci universe check")
        raise typer.Exit(code=1)
    source = HistoricalBarSource([instrument_id(EXCHANGE, symbol)], interval, t0, t1)
    bench = HistoricalBarSource([instrument_id(EXCHANGE, benchmark)], interval, t0, t1)
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    params = {
        "par": symbol,
        "intervalo": interval.value,
        "início": start,
        "fim": end,
        "capital (USDT)": capital,
        "referência": benchmark,
        "taxas": str(DEFAULT_FEES),
    }
    try:
        result = run_buy_and_hold(source=source, rules=rules, costs=costs, capital=Decimal(capital))
        prices = _close_points(source)
        bench_prices = _close_points(bench)
    except MissingDataError as exc:
        trials = _record_failure(params, str(exc))
        typer.echo(f"ERRO: {exc}.")
        typer.echo(
            "Escolha um período dentro dos dados guardados ou baixe mais com: "
            f"ci universe bars --interval {interval.value}"
        )
        typer.echo(
            f"Esta execução que falhou também foi registrada: tentativa nº {trials}"
            f" de '{DEMO_STRATEGY}'"
        )
        raise typer.Exit(code=1) from exc
    curve = result.equity_curve
    eq = equity_metrics(curve)
    years = years_between(curve[0].time, curve[-1].time)
    avg_equity = sum(p.equity for p in curve) / len(curve)
    tr = trade_metrics(result.round_trips(), average_equity=avg_equity, years=years)
    relative = _relative_lines(curve, bench_prices, benchmark)
    checks = _independent_check(result.trades, prices, rules[symbol].tick_size)
    title = f"Comprar {symbol} no início e vender no fim ({interval.value})"

    typer.echo(f"Estratégia: {title[0].lower()}{title[1:]}")
    typer.echo(f"Capital: {pt(float(Decimal(capital)))} USDT -> {pt(curve[-1].equity)} USDT")
    for block in (
        [*equity_lines(eq), *relative],
        trade_lines(tr),
        ["Retorno por mês (%):", *monthly_table(monthly_returns(curve))],
        ["Conferência independente (direto dos preços, sem o simulador):"]
        + [f"  {line}" for line in checks],
    ):
        typer.echo("")
        for line in block:
            typer.echo(line)
    fingerprints = Fingerprints(
        config_hash=config_hash(load_config(DEFAULT_CONFIG)),
        data_hash=data_hash(_bars_bytes(source, bench)),
        commit=git_commit(Path.cwd()),
        log_hash=result.log_hash,
    )
    now = SystemClock().now()
    page = (
        write_report(
            Report(
                title=title,
                headline=_headline(float(Decimal(capital)), curve[-1].equity),
                params=params,
                curve=curve,
                equity=eq,
                trades=tr,
                fingerprints=fingerprints,
                generated_at=now,
                extra_lines=relative,
                checks=checks,
            ),
            data_dir() / "reports" / "backtests",
        )
        if report
        else None
    )
    run_id = fingerprints.run_id(params)
    trials = record_run(
        Entry(
            recorded_at=now,
            strategy=DEMO_STRATEGY,
            params=params,
            status="ok",
            run_id=run_id,
            fingerprints=dict(fingerprints.__dict__),
            metrics={
                "total_return": eq.total_return,
                "cagr": eq.cagr,
                "sharpe": eq.sharpe,
                "max_drawdown": eq.max_drawdown.depth,
                "trades": tr.count,
            },
            report=str(page or ""),
        ),
        data_dir() / "research",
    )
    typer.echo("")
    if page is not None:
        typer.echo(f"Relatório: {page}")
    typer.echo(f"Registro de experimentos: tentativa nº {trials} de '{DEMO_STRATEGY}'")
    typer.echo(f"Execução (run id): {run_id}  commit {fingerprints.commit}")


def _record_failure(params: dict[str, str], error: str) -> int:
    return record_run(
        Entry(
            recorded_at=SystemClock().now(),
            strategy=DEMO_STRATEGY,
            params=params,
            status="falhou",
            error=error,
        ),
        data_dir() / "research",
    )


@backtest_app.command("benchmarks")
def backtest_benchmarks(
    start: str = typer.Option("2023-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    interval: BarInterval = BarInterval.H1,
    capital: str = typer.Option("1000", help="Capital em USDT (no DCA, dividido em aportes)"),
) -> None:
    """Os três benchmarks da SPEC, pelo mesmo simulador: BTC parado, DCA em BTC e 50/50."""
    first = _parse_month(start)
    last = _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    t1 = datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)
    rules = latest_symbol_rules()
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    rows: list[tuple[Benchmark, BenchmarkResult]] = []
    for bench in Benchmark:
        source = HistoricalBarSource(list(instruments_for(bench, EXCHANGE)), interval, t0, t1)
        try:
            result = run_benchmark(
                bench, source=source, rules=rules, costs=costs, capital=Decimal(capital)
            )
        except (MissingDataError, ValueError) as exc:
            typer.echo(f"ERRO em '{bench.label}': {exc}.")
            typer.echo(
                "Rode antes: ci universe check e ci universe bars --interval " + interval.value
            )
            raise typer.Exit(code=1) from exc
        rows.append((bench, result))
        _save_benchmark(bench, result, source, {"início": start, "fim": end, "capital": capital})
    typer.echo(f"Benchmarks de {start} a {end} ({interval.value}), capital {capital} USDT")
    typer.echo("")
    header = (
        f"{'':<38}{'Final':>10}{'Aportado':>10}{'Ao ano':>9}{'XIRR':>8}"
        f"{'Volat.':>8}{'Sharpe':>8}{'Queda':>8}{'Taxas':>8}{'Giro':>6}"
    )
    typer.echo(header)
    for bench, result in rows:
        eq = equity_metrics(result.curve)
        money = xirr(investor_cashflows(result.curve))
        typer.echo(
            f"{bench.label:<38}{pt(result.curve[-1].equity):>10}"
            f"{pt(float(result.deposited)):>10}{pt(eq.cagr * 100, 1) + '%':>9}"
            f"{'n/d' if money is None else pt(money * 100, 1) + '%':>8}"
            f"{pt(eq.volatility * 100, 1) + '%':>8}"
            f"{'n/d' if eq.sharpe is None else pt(eq.sharpe):>8}"
            f"{pt(eq.max_drawdown.depth * 100, 1) + '%':>8}"
            f"{pt(float(result.ledger.fees_quote)):>8}{pt(_turnover(result)):>6}"
        )
    typer.echo("")
    typer.echo("Ao ano = retorno ponderado pelo tempo (TWR), sem efeito dos aportes.")
    typer.echo("XIRR = retorno do seu dinheiro, considerando quando cada aporte entrou.")
    typer.echo("Giro = vezes por ano que o patrimônio foi negociado. Taxas em USDT.")
    typer.echo(
        "No DCA, volatilidade, Sharpe e queda também usam o TWR (desempenho de cada dólar"
        " enquanto aplicado); o quanto o SEU dinheiro rendeu está no XIRR e no valor final."
    )
    typer.echo(
        "Os benchmarks não vendem no fim (valem pelo último fechamento); por isso o"
        " 'ci backtest metrics', que vende, termina um pouco abaixo."
    )
    typer.echo("")
    typer.echo("Conferências:")
    ok = True
    for bench, result in rows:
        same_bar = result.same_bar_fills
        balanced = result.ledger.reconcile() == {}
        ok = ok and same_bar == 0 and balanced and not result.rejections
        extra = f"; {result.rebalances} rebalanceamentos" if bench is Benchmark.FIFTY_FIFTY else ""
        typer.echo(
            f"  {bench.label}: {_plural(len(result.fills), 'execução', 'execuções')},"
            f" {_plural(len(result.rejections), 'recusada', 'recusadas')},"
            f" {same_bar} no candle da decisão, contas {'fecham' if balanced else 'NÃO fecham'}"
            f"{extra}"
        )
    typer.echo(f"  Relatórios em {data_dir() / 'reports' / 'backtests'}")
    if not ok:
        raise typer.Exit(code=2)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _headline(deposited: float, final: float) -> str:
    change = final / deposited - 1 if deposited else 0.0
    return (
        f"Você colocou {pt(deposited)} USDT e terminou com {pt(final)} USDT"
        f" ({'+' if change >= 0 else ''}{pt(change * 100, 1)}%)."
    )


def _turnover(result: BenchmarkResult) -> float:
    curve = result.curve
    years = years_between(curve[0].time, curve[-1].time)
    avg = sum(p.equity for p in curve) / len(curve)
    return float(result.traded_notional) / avg / years if years > 0 and avg > 0 else 0.0


def _save_benchmark(
    bench: Benchmark, result: BenchmarkResult, source: HistoricalBarSource, extra: dict[str, str]
) -> None:
    params = {"benchmark": bench.value, "intervalo": source.interval.value, **extra}
    _save_flow_run(f"benchmark-{bench.value}", f"Benchmark: {bench.label}", params, result, source)


def _save_flow_run(
    name: str,
    title: str,
    params: dict[str, str],
    result: BenchmarkResult,
    source: HistoricalBarSource,
) -> tuple[Path, int]:
    """Report and registry entry for a run with deposits (benchmarks, L2)."""
    eq = equity_metrics(result.curve)
    fingerprints = Fingerprints(
        config_hash=config_hash(load_config(DEFAULT_CONFIG)),
        data_hash=data_hash(_bars_bytes(source)),
        commit=git_commit(Path.cwd()),
        log_hash=result.log_hash,
    )
    now = SystemClock().now()
    money = xirr(investor_cashflows(result.curve))
    page = write_report(
        Report(
            title=title,
            headline=_headline(float(result.deposited), result.curve[-1].equity),
            params=params,
            curve=result.curve,
            equity=eq,
            trades=trade_metrics([]),
            fingerprints=fingerprints,
            generated_at=now,
            extra_lines=[
                f"Total aportado: {pt(float(result.deposited))} USDT",
                "Retorno ponderado pelo dinheiro (XIRR): "
                + ("n/d" if money is None else f"{pt(money * 100, 1)}%"),
                f"Taxas pagas: {pt(float(result.ledger.fees_quote))} USDT",
                f"Giro (turnover): {pt(_turnover(result))} vezes o patrimônio por ano",
                "Estratégia de aporte: só compra e guarda, por isso não há operações fechadas"
                " (Trades = 0). O TWR mede cada dólar enquanto aplicado; o seu dinheiro rendeu"
                " o XIRR acima.",
            ],
        ),
        data_dir() / "reports" / "backtests",
    )
    trials = record_run(
        Entry(
            recorded_at=now,
            strategy=name,
            params=params,
            status="ok",
            run_id=fingerprints.run_id(params),
            fingerprints=dict(fingerprints.__dict__),
            metrics={
                "total_return": eq.total_return,
                "cagr": eq.cagr,
                "sharpe": eq.sharpe,
                "max_drawdown": eq.max_drawdown.depth,
                "trades": len(result.fills),
            },
            report=str(page),
        ),
        data_dir() / "research",
    )
    return page, trials


def _benchmark_rows(
    rules: Mapping[str, SymbolRules],
    costs: CostModel,
    capital: Decimal,
    interval: BarInterval,
    t0: datetime,
    t1: datetime,
) -> None:
    for bench in Benchmark:
        bsrc = HistoricalBarSource(list(instruments_for(bench, EXCHANGE)), interval, t0, t1)
        try:
            bres = run_benchmark(bench, source=bsrc, rules=rules, costs=costs, capital=capital)
        except (MissingDataError, ValueError):
            typer.echo(f"{bench.label:<38} sem dados")
            continue
        beq = equity_metrics(bres.curve)
        typer.echo(
            f"{bench.label:<38}{pt(beq.cagr * 100, 1) + '%':>9}"
            f"{'n/d' if beq.sharpe is None else pt(beq.sharpe):>8}"
            f"{pt(beq.max_drawdown.depth * 100, 1) + '%':>8}{'~98%':>11}"
        )


@dataclass(frozen=True)
class _StrategyInfo:
    make: Callable[[], Strategy]
    interval: BarInterval
    label: str
    card: str


STRATEGIES: dict[str, _StrategyInfo] = {
    "m1": _StrategyInfo(
        M1Trend, BarInterval.D1, "M1 seguir tendência", "docs/strategy_cards/M1_trend.md"
    ),
    "c1": _StrategyInfo(
        C1Breakout,
        BarInterval.H4,
        "C1 rompimento de volatilidade",
        "docs/strategy_cards/C1_breakout.md",
    ),
    # the universe is filled in by _m2_universe (point-in-time, from ci universe build)
    "m2": _StrategyInfo(
        M2Momentum,
        BarInterval.D1,
        "M2 momentum entre moedas",
        "docs/strategy_cards/M2_momentum.md",
    ),
    # the universe and the futures positioning are filled in by _universe_setup
    "c2": _StrategyInfo(
        lambda: C2Reversion(positioning=StoredPositioning()),
        BarInterval.H4,
        "C2 volta à média após limpeza",
        "docs/strategy_cards/C2_reversion.md",
    ),
    "m4": _StrategyInfo(
        lambda: M4Squeeze(funding=StoredPositioning()),
        BarInterval.D1,
        "M4 alta com a multidão na queda",
        "docs/strategy_cards/M4_squeeze.md",
    ),
    "m3": _StrategyInfo(
        M3Relative,
        BarInterval.D1,
        "M3 moeda barata contra o BTC",
        "docs/strategy_cards/M3_relative.md",
    ),
    # stablecoins and MVRV are read from ci data stablecoins / ci data blockchain
    "m5": _StrategyInfo(
        lambda: M5Liquidity(macro=_stored_macro()),
        BarInterval.D1,
        "M5 tendência com dinheiro novo",
        "docs/strategy_cards/M5_liquidity.md",
    ),
}
# strategies whose coins come from the point-in-time universe of each month
UNIVERSE_STRATEGIES = ("m2", "c2", "m4", "m3")

BTC_INST = "BINANCE:BTCUSDT"


def _m2_universe(t0: datetime, t1: datetime) -> tuple[list[UniverseMonth], list[str]]:
    """Universe months in force during ``[t0, t1)`` and every coin they contain (+ BTC)."""
    history = load_universe_history()
    if history.is_empty():
        raise MissingDataError("nenhum universo guardado; rode antes: ci universe build")
    by_month: dict[datetime, set[str]] = {}
    for row in history.iter_rows(named=True):
        start = row["rebalance_time"]
        if start < t1:
            by_month.setdefault(start, set()).add(str(row["instrument_id"]))
    starts = sorted(by_month)
    in_force = [m for m in starts if m >= t0]
    before = [m for m in starts if m <= t0]
    if before:
        in_force = sorted({before[-1], *in_force})
    if not in_force:
        raise MissingDataError(f"sem universo entre {t0:%Y-%m} e {t1:%Y-%m}")
    months = [UniverseMonth(m, frozenset(by_month[m])) for m in in_force]
    insts: set[str] = {BTC_INST}
    for m in months:
        insts |= m.instruments
    return months, sorted(insts)


def _stored_macro() -> StoredMacro:
    """Stablecoins and MVRV for M5, or exit when they were never downloaded."""
    macro = StoredMacro()
    if not macro.has_data:
        typer.echo("ERRO: faltam os dados de stablecoins ou da blockchain.")
        typer.echo("Rode antes: ci data stablecoins e ci data blockchain")
        raise typer.Exit(code=1)
    return macro


_MIGRATION_WARNED: set[str] = set()


def _migrations(
    insts: list[str],
    interval: BarInterval,
    t0: datetime,
    t1: datetime,
    rules: Mapping[str, SymbolRules],
) -> tuple[list[str], dict[str, Migration]]:
    """Coins of the run that changed name (configs/universe.yaml): the new coin is loaded so a
    held old coin is settled at the swap instead of staying frozen at its last price."""
    loaded, migrations, missing = migrations_for(
        insts, load_universe_config(DEFAULT_UNIVERSE_CONFIG), interval, t0, t1
    )
    for old, m in list(migrations.items()):
        if m.new.split(":", 1)[1] not in rules:
            del migrations[old]
            loaded.remove(m.new)
            missing.append(f"{old.split(':', 1)[1]}→{m.new.split(':', 1)[1]} (sem regras)")
    for item in missing:
        if item not in _MIGRATION_WARNED:
            _MIGRATION_WARNED.add(item)
            typer.echo(
                f"AVISO: troca de nome {item} sem velas guardadas da moeda nova no período;"
                " uma posição nela ficaria parada no último preço."
            )
    _warn_gaps(loaded, interval, t0, t1)
    return loaded, migrations


def _warn_gaps(insts: list[str], interval: BarInterval, t0: datetime, t1: datetime) -> None:
    """Say on screen when stored candles have holes inside the period (once per coin)."""
    for inst in insts:
        key = f"gap:{inst}:{interval.value}:{t0:%Y%m%d}:{t1:%Y%m%d}"
        if key in _MIGRATION_WARNED:
            continue
        _MIGRATION_WARNED.add(key)
        bars = load_bars(inst, interval)
        if bars.is_empty():
            continue
        bars = bars.filter((pl.col("open_time") >= t0) & (pl.col("open_time") < t1))
        gaps = find_gaps(bars, interval)
        if gaps.is_empty():
            continue
        total = int(gaps["missing_bars"].sum())
        first = gaps.row(0, named=True)
        symbol = inst.split(":", 1)[1]
        typer.echo(
            f"AVISO: {symbol} tem {total} vela(s) de {interval.value} faltando no período"
            f" ({gaps.height} buraco(s); o primeiro de {first['gap_start']:%Y-%m-%d}"
            f" a {first['gap_end'] - interval.duration:%Y-%m-%d}, inclusive)."
            f" Para completar: ci data download {symbol}"
            f" --interval {interval.value} --start AAAA-MM --end AAAA-MM"
        )


def _universe_setup(
    name: str, t0: datetime, t1: datetime
) -> tuple[Strategy, list[str], list[UniverseMonth]]:
    """M2, C2, M4 or M3 with the point-in-time universe of the period and its pairs (exits
    on no data)."""
    try:
        months, insts = _m2_universe(t0, t1)
    except MissingDataError as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    pairs = [i.split(":", 1)[1] for i in insts]
    if name == "c2":
        return C2Reversion(positioning=_stored_positioning(insts), universe=months), pairs, months
    if name == "m4":
        return M4Squeeze(funding=_stored_positioning(insts), universe=months), pairs, months
    if name == "m3":
        return M3Relative(universe=months), pairs, months
    return M2Momentum(universe=months), pairs, months


def _stored_positioning(insts: list[str]) -> StoredPositioning:
    """Futures positioning for C2, or exit when none of the coins has it stored."""
    positioning = StoredPositioning()
    covered = [i for i in insts if positioning.perpetual(i) is not None]
    if not covered:
        typer.echo("ERRO: nenhum funding ou open interest guardado para as moedas do universo.")
        typer.echo("Rode antes: ci data posicionamento")
        raise typer.Exit(code=1)
    typer.echo(
        f"Moedas com dados do mercado futuro guardados: {len(covered)} de {len(insts)}"
        " (as outras ficam sem sinal)."
    )
    return positioning


def _reference_row(
    name: str,
    rules: Mapping[str, SymbolRules],
    costs: CostModel,
    capital: Decimal,
    t0: datetime,
    t1: datetime,
    risk: Decimal,
    universe: tuple[list[UniverseMonth], list[str]] | None = None,
) -> str:
    """Benchmark row of a card: another strategy in the same period. C1 and M1 run on their
    own pairs (BTC and ETH); M4 runs on the same universe, with the stored funding."""
    project = load_config(DEFAULT_CONFIG)
    info = STRATEGIES[name]
    if universe is None:
        strategy = info.make()
        insts = [instrument_id(EXCHANGE, p) for p in ("BTCUSDT", "ETHUSDT")]
        label = f"{name.upper()} (BTC e ETH, mesmo período)"
    else:
        months, insts = universe
        strategy = M4Squeeze(funding=StoredPositioning(), universe=months)
        label = f"{name.upper()} (mesmo universo e período)"
    try:
        loaded, migrations = _migrations(insts, info.interval, t0, t1, rules)
        result = run_strategy(
            strategy,
            source=HistoricalBarSource(loaded, info.interval, t0, t1),
            rules=rules,
            costs=costs,
            sizing=SizingConfig.from_project(project, risk_per_trade=risk),
            limits=RiskLimits.from_project(project, max_trade_risk=risk),
            capital=capital,
            migrations=migrations,
        )
    except (MissingDataError, ValueError):
        return f"{label:<38} sem dados"
    ceq = equity_metrics(result.curve)
    return (
        f"{label:<38}{pt(ceq.cagr * 100, 1) + '%':>9}"
        f"{'n/d' if ceq.sharpe is None else pt(ceq.sharpe):>8}"
        f"{pt(ceq.max_drawdown.depth * 100, 1) + '%':>8}"
        f"{pt(result.average_exposure * 100, 1) + '%':>11}"
    )


def _m2_basket_line(
    months: list[UniverseMonth], insts: list[str], t0: datetime, t1: datetime, capital: Decimal
) -> str:
    """Benchmark row of the M2 card: equal basket of the universe, rebuilt monthly."""
    frame = HistoricalBarSource(insts, BarInterval.D1, t0, t1).frame()
    closes: dict[str, dict[datetime, float]] = {}
    for row in frame.select("instrument_id", "available_time", "close").iter_rows():
        closes.setdefault(str(row[0]), {})[row[1]] = float(row[2])
    days = sorted({d for c in closes.values() for d in c})
    curve = equal_basket(
        closes, [(m.start, m.instruments) for m in months], days, capital=float(capital)
    )
    beq = equity_metrics(curve)
    return (
        f"{'Cesta igual do universo (sem custos)':<38}{pt(beq.cagr * 100, 1) + '%':>9}"
        f"{'n/d' if beq.sharpe is None else pt(beq.sharpe):>8}"
        f"{pt(beq.max_drawdown.depth * 100, 1) + '%':>8}{'~100%':>11}"
    )


def _strategy_comparison(
    info: _StrategyInfo,
    eq: EquityMetrics,
    result: StrategyResult,
    risk: Decimal,
    bench_args: tuple[
        Mapping[str, SymbolRules], CostModel, Decimal, BarInterval, datetime, datetime
    ],
) -> None:
    """The strategy next to the three benchmarks on the same data."""
    typer.echo("Comparação com os benchmarks no mesmo período (mesmo capital, mesmo intervalo):")
    typer.echo(f"{'':<38}{'Ao ano':>9}{'Sharpe':>8}{'Queda':>8}{'Exposição':>11}")
    typer.echo(
        f"{info.label.split()[0] + ' (esta estratégia)':<38}{pt(eq.cagr * 100, 1) + '%':>9}"
        f"{'n/d' if eq.sharpe is None else pt(eq.sharpe):>8}"
        f"{pt(eq.max_drawdown.depth * 100, 1) + '%':>8}"
        f"{pt(result.average_exposure * 100, 1) + '%':>11}"
    )
    _benchmark_rows(*bench_args)
    typer.echo(
        f"Com risco de {pt(float(risk) * 100, 2)}% por operação a estratégia fica pouco"
        " exposta: compare Sharpe e queda, não o valor final (veja"
        f" {info.card})."
    )
    typer.echo(
        f"Os benchmarks aqui usam velas de {bench_args[3].value}, por isso a queda máxima"
        " pode diferir um pouco da do comando ci backtest benchmarks (que usa velas de 1h)."
    )


def _simulated_risk(risk_pct: str, configured: Decimal) -> Decimal:
    """Risk per trade for a simulation: the config value unless overridden (in %)."""
    risk = Decimal(risk_pct.replace(",", ".")) / 100 if risk_pct else configured
    if not Decimal(0) < risk < Decimal("0.05"):
        typer.echo("ERRO: --risco-por-operacao tem de ficar entre 0 e 5 (por cento).")
        raise typer.Exit(code=1)
    return risk


@backtest_app.command("strategy")
def backtest_strategy(  # noqa: PLR0915 - one linear report, m2/c2 add their universe
    name: str = typer.Option(
        "m1",
        "--strategy",
        help="Estratégia: m1, c1, m2, c2, m4, m3 ou m5 (m2, c2, m4 e m3 usam o universo do mês)",
    ),
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", help="Pares separados por vírgula"),
    start: str = typer.Option("2023-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    interval_text: str = typer.Option(
        "", "--interval", help="Velas (padrão: as da ficha da estratégia; m1 = 1d, c1 = 4h)"
    ),
    capital: str = typer.Option(
        "4000", help="Capital em USDT (padrão: subcarteira média, 40% de R$ 10 mil)"
    ),
    risk_pct: str = typer.Option(
        "",
        "--risco-por-operacao",
        help="Só simulação: risco por operação em %, no lugar do configs/base.yaml (ex.: 1)",
    ),
) -> None:
    """Roda uma estratégia pela cadeia completa (sinal, tamanho, risco, ordens, simulador)."""
    info = STRATEGIES.get(name)
    if info is None:
        typer.echo(f"ERRO: estratégia desconhecida '{name}'. Disponíveis: {', '.join(STRATEGIES)}")
        raise typer.Exit(code=1)
    interval = BarInterval(interval_text) if interval_text else info.interval
    t0, t1 = _period(start, end)
    pairs = [p.strip().upper() for p in symbols.split(",") if p.strip()]
    strategy = info.make()
    months: list[UniverseMonth] = []
    universe = name in UNIVERSE_STRATEGIES
    if universe:  # the coins come from the point-in-time universe, not from --symbols
        strategy, pairs, months = _universe_setup(name, t0, t1)
    rules = for_history(latest_symbol_rules())  # delisted pairs were tradable back then
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    project = load_config(DEFAULT_CONFIG)
    loaded, migrations = _migrations(
        [instrument_id(EXCHANGE, p) for p in pairs], interval, t0, t1, rules
    )
    source = HistoricalBarSource(loaded, interval, t0, t1)
    configured = Decimal(str(project.capital.risco_maximo_por_trade))
    risk = _simulated_risk(risk_pct, configured)
    params = {
        "estratégia": f"{strategy.strategy_id} v{strategy.version}",
        "pares": "universo point-in-time" if universe else ",".join(pairs),
        "intervalo": interval.value,
        "início": start,
        "fim": end,
        "capital (USDT)": capital,
        "risco por operação": f"{pt(float(risk) * 100, 2)}%",
    }
    if risk != configured:
        typer.echo(
            f"SIMULAÇÃO: risco por operação de {pt(float(risk) * 100, 2)}% (o configurado é"
            f" {pt(float(configured) * 100, 2)}%; nada foi alterado no configs/base.yaml)."
        )
        typer.echo("")
    try:
        result = run_strategy(
            strategy,
            source=source,
            rules=rules,
            costs=costs,
            sizing=SizingConfig.from_project(project, risk_per_trade=risk),
            limits=RiskLimits.from_project(project, max_trade_risk=risk),
            capital=Decimal(capital),
            migrations=migrations,
        )
    except (MissingDataError, ValueError) as exc:
        record_run(
            Entry(SystemClock().now(), strategy.strategy_id, params, "falhou", error=str(exc)),
            data_dir() / "research",
        )
        typer.echo(f"ERRO: {exc}.")
        typer.echo(f"Rode antes: ci universe check e ci universe bars --interval {interval.value}")
        raise typer.Exit(code=1) from exc
    curve = result.curve
    eq = equity_metrics(curve)
    years = years_between(curve[0].time, curve[-1].time)
    avg_equity = sum(p.equity for p in curve) / len(curve)
    tr = trade_metrics(result.trades, average_equity=avg_equity, years=years)
    btc = HistoricalBarSource([instrument_id(EXCHANGE, "BTCUSDT")], interval, t0, t1)
    relative = _relative_lines(curve, _close_points(btc), "BTCUSDT")
    exposure = (
        f"Parte do capital investida, em média: {pt(result.average_exposure * 100, 1)}%"
        " (o resto fica parado em USDT)"
    )
    where = (
        f"universo point-in-time ({len(pairs)} moedas passaram por ele no período)"
        if universe
        else ", ".join(pairs)
    )
    typer.echo(f"Estratégia {strategy.strategy_id} v{strategy.version} em {where}")
    typer.echo(f"Capital: {pt(float(Decimal(capital)))} USDT -> {pt(curve[-1].equity)} USDT")
    for block in (
        [*equity_lines(eq), exposure, *relative],
        trade_lines(tr),
        [
            f"Sinais: {len(result.signals)}   Ordens: {len(result.intents)}"
            f"   Execuções: {len(result.fills)}",
            f"Recusas do controle de risco: {len(result.vetoes)}"
            f"   Ordens recusadas pela corretora simulada: {len(result.rejections)}",
            f"Execuções no candle da decisão: {result.same_bar_fills} (tem de ser 0)",
        ],
    ):
        typer.echo("")
        for line in block:
            typer.echo(line)
    typer.echo("")
    _strategy_comparison(info, eq, result, risk, (rules, costs, Decimal(capital), interval, t0, t1))
    if universe:
        try:
            basket = _m2_basket_line(
                months, [instrument_id(EXCHANGE, p) for p in pairs], t0, t1, Decimal(capital)
            )
        except (MissingDataError, ValueError):
            basket = f"{'Cesta igual do universo (sem custos)':<38} sem dados (velas de 1d)"
        typer.echo(basket)
    reference = {"c2": "c1", "m4": "m1", "m5": "m1"}.get(name)
    if reference is not None:
        typer.echo(_reference_row(reference, rules, costs, Decimal(capital), t0, t1, risk))
    if name == "m3":
        insts_m3 = [instrument_id(EXCHANGE, p) for p in pairs]
        typer.echo(
            _reference_row("m4", rules, costs, Decimal(capital), t0, t1, risk, (months, insts_m3))
        )
    fingerprints = Fingerprints(
        config_hash=config_hash(project),
        data_hash=data_hash(_bars_bytes(source)),
        commit=git_commit(Path.cwd()),
        log_hash=result.log_hash,
    )
    now = SystemClock().now()
    page = write_report(
        Report(
            title=f"Estratégia {strategy.strategy_id} v{strategy.version}: {where}",
            headline=_headline(float(Decimal(capital)), curve[-1].equity),
            params=params,
            curve=curve,
            equity=eq,
            trades=tr,
            fingerprints=fingerprints,
            generated_at=now,
            extra_lines=[exposure, *relative],
        ),
        data_dir() / "reports" / "backtests",
    )
    trials = record_run(
        Entry(
            recorded_at=now,
            strategy=strategy.strategy_id,
            params=params,
            status="ok",
            run_id=fingerprints.run_id(params),
            fingerprints=dict(fingerprints.__dict__),
            metrics={
                "total_return": eq.total_return,
                "cagr": eq.cagr,
                "sharpe": eq.sharpe,
                "max_drawdown": eq.max_drawdown.depth,
                "trades": tr.count,
            },
            report=str(page),
        ),
        data_dir() / "research",
    )
    typer.echo("")
    typer.echo(f"Relatório: {page}")
    typer.echo(f"Registro de experimentos: tentativa nº {trials} de '{strategy.strategy_id}'")
    if result.same_bar_fills or result.ledger.reconcile():
        raise typer.Exit(code=2)


def _leak_verdicts(results: list[LeakResult]) -> tuple[list[str], int]:
    """One line per cutoff, plus how many checks failed."""
    lines: list[str] = []
    failures = 0
    for r in results:
        if r.ok:
            verdict = "OK"
        elif not r.same_past:
            verdict = f"FALHOU: VAZAMENTO ({r.detail})"
        else:
            verdict = "inconclusivo (os preços trocados não mudaram nada depois do corte)"
        lines.append(f"  corte em {r.cutoff:%Y-%m-%d %H:%M}: {verdict}")
        failures += 0 if r.same_past else 1
    if not any(r.future_changed for r in results):
        lines.append("  nenhum corte mudou o resultado depois dele: teste sem valor neste caso")
        failures += 1
    return lines, failures


@backtest_app.command("leakage")
def backtest_leakage(
    start: str = typer.Option("2023-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    interval: BarInterval = BarInterval.H1,
    cutoffs: int = typer.Option(5, help="Quantos pontos de corte testar"),
    only: str = typer.Option(
        "",
        "--cases",
        help="Só estes casos, separados por vírgula: demo, bh-btc, dca-btc, 5050-btc-eth,"
        " m1, c1, l2, l1",
    ),
) -> None:
    """Teste anti-vazamento: bagunça os preços do futuro e confere que o passado não muda."""
    first = _parse_month(start)
    last = _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    t1 = datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)
    rules = latest_symbol_rules()
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    capital = Decimal(1000)

    def demo(src: HistoricalBarSource) -> Trace:
        res = run_buy_and_hold(source=src, rules=rules, costs=costs, capital=capital)
        fills = [f for t in res.trades for f in t.fills]
        return Trace([], fills, res.equity_curve)

    def bench_runner(bench: Benchmark) -> Callable[[HistoricalBarSource], Trace]:
        def run(src: HistoricalBarSource) -> Trace:
            res = run_benchmark(bench, source=src, rules=rules, costs=costs, capital=capital)
            return Trace(res.intents, res.fills, res.curve)

        return run

    project = load_config(DEFAULT_CONFIG)

    def strategy_runner(make: Callable[[], Strategy]) -> Callable[[HistoricalBarSource], Trace]:
        def run(src: HistoricalBarSource) -> Trace:
            res = run_strategy(
                make(),
                source=src,
                rules=rules,
                costs=costs,
                sizing=SizingConfig.from_project(project),
                limits=RiskLimits.from_project(project),
                capital=capital,
            )
            return Trace(res.intents, res.fills, res.curve)

        return run

    def l2(src: HistoricalBarSource) -> Trace:
        r = run_l2(source=src, rules=rules, costs=costs, capital=capital, invest_from=src.start)
        return Trace(r.result.intents, r.result.fills, r.result.curve)

    def l1(src: HistoricalBarSource) -> Trace:
        r = run_l1(source=src, rules=rules, costs=costs, capital=capital).result
        return Trace(r.intents, r.fills, r.curve)

    btc = [instrument_id(EXCHANGE, "BTCUSDT")]
    pair = [instrument_id(EXCHANGE, s) for s in ("BTCUSDT", "ETHUSDT")]
    all_cases: list[
        tuple[str, str, list[str], BarInterval, Callable[[HistoricalBarSource], Trace]]
    ] = [
        ("demo", "Demonstração comprar e vender", btc, interval, demo),
        *(
            (b.value, b.label, list(instruments_for(b, EXCHANGE)), interval, bench_runner(b))
            for b in Benchmark
        ),
        *(
            (
                key,
                f"Estratégia {info.label} (velas de {info.interval.value})",
                [instrument_id(EXCHANGE, s) for s in ("BTCUSDT", "ETHUSDT")],
                info.interval,
                strategy_runner(info.make),
            )
            for key, info in STRATEGIES.items()
        ),
        ("l2", "Estratégia L2 DCA inteligente (velas de 1d)", btc, BarInterval.D1, l2),
        ("l1", "Estratégia L1 BTC e ETH com bandas (velas de 1d)", pair, BarInterval.D1, l1),
    ]
    wanted = {w.strip() for w in only.split(",") if w.strip()}
    unknown = wanted - {c[0] for c in all_cases}
    if unknown:
        typer.echo(f"ERRO: caso desconhecido: {', '.join(sorted(unknown))}")
        raise typer.Exit(code=1)
    cases = [c[1:] for c in all_cases if not wanted or c[0] in wanted]
    typer.echo(
        f"Para cada caso: {cutoffs} pontos de corte igualmente espaçados no período; depois de"
        " cada um os preços viram um caminho aleatório (sorteio fixo: o teste sempre dá o"
        " mesmo resultado)."
    )
    typer.echo(
        "OK = tudo o que foi decidido e executado ANTES do corte ficou idêntico, e o"
        " resultado DEPOIS do corte mudou (prova de que os preços trocados foram usados)."
    )
    typer.echo("")
    failures = 0
    for label, instruments, case_interval, run in cases:
        source = HistoricalBarSource(instruments, case_interval, t0, t1)
        typer.echo(f"{label} (rodando...)")
        try:
            results = check_no_lookahead(run, source, spread_cutoffs(source, cutoffs))
        except (MissingDataError, ValueError) as exc:
            typer.echo(f"ERRO em '{label}': {exc}")
            raise typer.Exit(code=1) from exc
        lines, bad = _leak_verdicts(results)
        for line in lines:
            typer.echo(line)
        failures += bad
    typer.echo("")
    if failures:
        typer.echo(f"PROBLEMA em {failures} verificação(ões): veja acima.")
        raise typer.Exit(code=2)
    typer.echo("Nenhum vazamento: o futuro não altera nenhuma decisão do passado.")


def _registry_assets(params: object) -> str:
    """Which pairs a registry entry used, shortened to fit the table."""
    if not isinstance(params, dict):
        return ""
    found = cast("dict[str, object]", params)
    value = found.get("par") or found.get("pares") or ""
    if not value and found.get("benchmark"):
        value = "BTC,ETH" if "eth" in str(found["benchmark"]) else "BTCUSDT"
    return str(value).replace("USDT", "") if "," in str(value) else str(value)


@research_app.command("registry")
def research_registry(
    last: int = typer.Option(20, help="Quantas execuções mostrar (as mais recentes)"),
) -> None:
    """Lista o registro de experimentos e confere que nenhuma linha foi apagada ou alterada."""
    folder = data_dir() / "research"
    try:
        entries = verify_registry(folder)
    except RegistryError as exc:
        typer.echo(f"ERRO: {exc}")
        raise typer.Exit(code=2) from exc
    if not entries:
        typer.echo("Registro vazio: rode um backtest (ex.: ci backtest metrics).")
        return
    typer.echo(
        f"{'Quando (UTC)':<17} {'Estratégia':<23} {'Ativos':<16} {'Situação':<10} "
        f"{'CAGR':>7} {'Sharpe':>7} {'Queda':>7}  run id"
    )
    shown = list(zip(entries, repeats(entries), strict=True))[-last:]
    for e, repeated in shown:
        params = e["params"]
        pair = _registry_assets(params)
        cagr, sharpe, dd = (registry_metric(e, k) for k in ("cagr", "sharpe", "max_drawdown"))
        typer.echo(
            f"{str(e['recorded_at'])[:16].replace('T', ' '):<17} {e['strategy']!s:<23} "
            f"{pair:<16} {str(e['status']) + (' (rep.)' if repeated else ''):<10} "
            f"{'-' if cagr is None else pt(cagr * 100, 1) + '%':>7} "
            f"{'-' if sharpe is None else pt(sharpe):>7} "
            f"{'-' if dd is None else pt(dd * 100, 1) + '%':>7}  {e['run_id'] or '-'}"
        )
    typer.echo("")
    typer.echo(f"Total de execuções registradas: {len(entries)} (registro íntegro)")
    for name, count in trial_counts(entries).items():
        typer.echo(f"Tentativas distintas de '{name}': {count}")
    if any(repeats(entries)):
        typer.echo(
            "(rep.) = repetição exata de uma execução anterior: não conta como nova tentativa"
        )


RISK_CHECK_LABELS = {
    "pair": "par/valor mínimo",
    "stop": "stop",
    "price": "preço",
    "cost_to_risk": "custo/risco",
    "daily_loss": "perda do dia",
    "drawdown": "queda desde o pico",
    "kill_switch": "botão de emergência",
    "state": "dados de risco",
    "fat_finger": "ordem grande demais",
    "price_deviation": "preço longe do livro",
    "cash": "saldo",
    "order_rate": "ordens por minuto",
    "duplicate": "ordem repetida",
    "averaging_down": "preço médio contra a posição",
    "strategy_paused": "estratégia pausada",
    "strategy_drawdown": "queda da estratégia",
    "strategy_losses": "perdas seguidas",
    "gross_exposure": "exposição total",
    "exchange_health": "saúde da exchange",
    "depeg": "stablecoin fora de 1 dólar",
}


def _pt_decimals(text: str) -> str:
    """Troca o ponto decimal por vírgula nos números do texto (apresentação pt-BR)."""
    return re.sub(r"(\d)\.(\d)", r"\1,\2", text)


def _risk_verdict(
    limits: RiskLimits, target: TargetPosition, price: Decimal, cash: Decimal, rules: SymbolRules
) -> None:
    state = RiskState(
        price=price,
        current_qty=Decimal(0),
        sleeve_equity=cash,
        sleeve_equity_day_start=cash,
        scope_equity=cash,
        scope_peak_equity=cash,
    )
    engine = RiskEngine(limits, CostModel(load_fee_schedule(DEFAULT_FEES)))
    decision = engine.evaluate(target, state, rules)
    if decision.approved:
        typer.echo(f"Controle de risco: APROVADO ({decision.adjusted_qty} {rules.symbol})")
        return
    reasons = "; ".join(
        f"{RISK_CHECK_LABELS.get(c.name, c.name)}: {_pt_decimals(c.detail)}"
        for c in decision.checks
        if not c.passed
    )
    typer.echo(f"Controle de risco: RECUSADO ({reasons})")
    raise typer.Exit(code=2)


@backtest_app.command("size")
def backtest_size(
    symbol: str = typer.Option("BTCUSDT", help="Par"),
    equity: str = typer.Option("700", help="Capital da subcarteira em USDT"),
    stop_pct: str = typer.Option("5", help="Distância do stop abaixo do preço, em %"),
    max_asset: str | None = typer.Option(
        None, help="Simular outro máximo por ativo (0.30 = 30%); padrão: configs/base.yaml"
    ),
    config: Path = DEFAULT_CONFIG,
) -> None:
    """Mostra o tamanho de posição calculado pelo risco, com o último preço guardado."""
    inst = instrument_id(EXCHANGE, symbol)
    bars = load_bars(inst, BarInterval.D1)
    rules = latest_symbol_rules()
    if bars.is_empty() or symbol not in rules:
        typer.echo(
            f"ERRO: sem candles diários ou regras de {symbol}. Rode antes: ci universe check"
        )
        raise typer.Exit(code=1)
    last = bars.row(-1, named=True)
    price = Decimal(repr(last["close"]))
    stop = price * (1 - Decimal(stop_pct) / 100)
    when: datetime = last["available_time"]
    project = load_config(config)
    cap_override = Decimal(max_asset) if max_asset is not None else None
    cfg = SizingConfig.from_project(project, max_asset_fraction=cap_override)
    max_ratio = Decimal(str(project.capital.custo_maximo_por_trade_em_R))
    sig = Signal(
        event_id="demo",
        event_time=when,
        available_time=when,
        sleeve=SleeveId.MEDIUM,
        strategy_id="demo",
        strategy_version="0",
        instrument=inst,
        direction=Direction.LONG,
        strength=1.0,
        confidence=1.0,
        horizon=timedelta(days=1),
        valid_until=when + timedelta(days=1),
        invalidation_price=stop,
    )
    try:
        result = size_signal(
            sig,
            sleeve=SleeveId.MEDIUM,
            cfg=cfg,
            price=price,
            equity=Decimal(equity),
            step_size=rules[symbol].step_size,
        )
    except SizingError as exc:
        typer.echo(f"ERRO: {exc}")
        raise typer.Exit(code=1) from exc
    qty = result.target.target_qty
    notional = qty * price
    costs = CostModel(load_fee_schedule(DEFAULT_FEES)).round_trip(symbol, notional).total
    risk = result.money_at_risk
    labels = {
        "risk": "pelo risco por operação",
        "cap": "pelo máximo por ativo",
        "vol": "pela volatilidade",
    }
    exponent = rules[symbol].tick_size.normalize().as_tuple().exponent
    places = max(2, -exponent if isinstance(exponent, int) else 2)
    day = f"{last['open_time']:%Y-%m-%d}"
    typer.echo(f"Preço ({day}): {pt(float(price), places)}  stop: {pt(float(stop), places)}")
    cash = Decimal(equity)
    budget = cfg.risk_per_trade * cash
    typer.echo(
        f"Risco por operação (configs/base.yaml): {pt(float(cfg.risk_per_trade) * 100)}% "
        f"de {pt(float(cash))} USDT = {pt(float(budget))} USDT"
    )
    limit = labels.get(result.binding, result.binding)
    typer.echo(f"Quantidade: {qty} ({pt(float(notional))} USDT), limitada {limit}")
    typer.echo(f"Perda se o stop for atingido: {pt(float(risk))} USDT")
    if risk > 0:
        ratio = cost_to_risk(costs, risk)
        typer.echo(
            f"Custo estimado ida e volta: {pt(float(costs))} USDT "
            f"(custo/risco {pt(float(ratio))}; limite {pt(float(max_ratio))})"
        )
        if ratio > max_ratio:
            typer.echo("ACIMA DO LIMITE: os custos comeriam a vantagem")
    minimum = rules[symbol].min_notional
    if notional < minimum:
        typer.echo(f"ATENÇÃO: abaixo do valor mínimo de ordem da Binance ({minimum:g} USDT)")
    limits = RiskLimits.from_project(project, max_asset_fraction=cap_override)
    _risk_verdict(limits, result.target, price, Decimal(equity), rules[symbol])


def _parse_lookbacks(text: str) -> list[tuple[int, ...]]:
    sets: list[tuple[int, ...]] = []
    for part in text.split(";"):
        try:
            values = tuple(int(v) for v in part.split(",") if v.strip())
        except ValueError:
            values = ()
        if not values or min(values) < 2:
            typer.echo(f"ERRO: conjunto de janelas inválido: '{part}' (ex.: 20,60,120)")
            raise typer.Exit(code=1)
        sets.append(values)
    return sets


def _screen_points(res: ScreenResult, t0: datetime) -> list[EquityPoint]:
    """The screening curve from ``t0`` on, rebased so every variation starts at 1."""
    kept = [(t, e) for t, e in zip(res.times, res.equity, strict=True) if t >= t0]
    base = kept[0][1]
    return [EquityPoint(t, e / base) for t, e in kept]


def _variation_data_hash(
    insts: list[str], lookbacks: tuple[int, ...], t0: datetime, t1: datetime
) -> str:
    warm = M1Params(lookbacks=lookbacks).warmup
    return data_hash(
        _bars_bytes(HistoricalBarSource(insts, BarInterval.D1, t0 - timedelta(days=warm), t1))
    )


@research_app.command("screen")
def research_screen(
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", help="Pares separados por vírgula"),
    start: str = typer.Option("2023-01", help="Primeiro mês avaliado, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    lookbacks: str = typer.Option(
        "10,30,60;20,60,120;30,90,180;50,100,200",
        help="Variações das janelas de tendência (dias), separadas por ponto e vírgula",
    ),
) -> None:
    """Triagem rápida da M1: testa várias janelas em segundos (sem o simulador completo)."""
    sets = _parse_lookbacks(lookbacks)
    first, last = _parse_month(start), _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    t1 = datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)
    warm = max(M1Params(lookbacks=lb).warmup for lb in sets)
    pairs = [p.strip().upper() for p in symbols.split(",") if p.strip()]
    insts = [instrument_id(EXCHANGE, p) for p in pairs]
    source = HistoricalBarSource(insts, BarInterval.D1, t0 - timedelta(days=warm), t1)
    try:
        frame = source.frame()
        default = M1Params()
        parity = m1_parity(
            HistoricalBarSource(insts, BarInterval.D1, t0 - timedelta(days=default.warmup), t1),
            default,
        )
    except MissingDataError as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    probe = Decimal(1000)
    side = float(costs.estimate(pairs[0], probe).total / probe)
    typer.echo(
        f"Conferência com o simulador (M1 configurada, {t0:%Y-%m-%d} a {t1:%Y-%m-%d}):"
        f" {parity.engine_signals} sinais,"
        f" {'todos idênticos' if parity.ok else 'DIFERENÇAS ENCONTRADAS'}"
    )
    for line in parity.mismatches:
        typer.echo(f"  {line}")
    if not parity.ok:
        raise typer.Exit(code=2)
    typer.echo("")
    typer.echo(
        f"Período avaliado: {t0:%Y-%m-%d} a {t1:%Y-%m-%d}, o mesmo para todas as variações"
        f" (os dados começam {warm} dias antes, para o aquecimento das janelas)."
    )
    typer.echo(
        f"Como a triagem calcula: metade do dinheiro em cada par quando o sinal é de compra;"
        f" custo de {pt(side * 100, 2)}% por compra ou venda."
    )
    typer.echo(
        "ATENÇÃO: estes números NÃO são o que a M1 renderia. A M1 de verdade usa o tamanho"
        " por risco e fica muito menos investida (veja ci backtest strategy). A triagem"
        " serve só para comparar as variações entre si."
    )
    typer.echo(
        f"{'Janelas (dias)':<20}{'Ao ano':>9}{'Sharpe':>8}{'Queda':>8}"
        f"{'Investido':>11}{'Trocas':>8}"
    )
    now = SystemClock().now()
    for lb in sets:
        res = screen_m1(frame, M1Params(lookbacks=lb), side)
        eq = equity_metrics(_screen_points(res, t0))
        label = ",".join(str(n) for n in lb)
        shown = f"{label} (padrão)" if lb == M1Params().lookbacks else label
        typer.echo(
            f"{shown:<20}{pt(eq.cagr * 100, 1) + '%':>9}"
            f"{'n/d' if eq.sharpe is None else pt(eq.sharpe):>8}"
            f"{pt(eq.max_drawdown.depth * 100, 1) + '%':>8}"
            f"{pt(res.exposure * 100, 0) + '%':>11}{res.changes:>8}"
        )
        params = {
            "modo": "triagem",
            "pares": ",".join(pairs),
            "janelas": label,
            "início": start,
            "fim": end,
        }
        record_run(
            Entry(
                now,
                "m1-trend",
                params,
                "triagem",
                # only the bars this variation uses: re-running it is not a new attempt
                fingerprints={"data_hash": _variation_data_hash(insts, lb, t0, t1)},
                metrics={
                    "cagr": eq.cagr,
                    "sharpe": eq.sharpe,
                    "max_drawdown": eq.max_drawdown.depth,
                },
            ),
            data_dir() / "research",
        )
    typer.echo("")
    typer.echo(
        f"Cada variação foi anotada no registro de experimentos ({len(sets)} tentativas):"
        " testar muitas e ficar com a melhor aumenta a chance de o resultado ser sorte."
        " Repetir exatamente a mesma variação não conta de novo."
    )


GRID_SHORT = (5, 10, 20)
GRID_MID = (30, 60)
GRID_LONG = (90, 120, 180)


def _m1_grid() -> list[M1Params]:
    return [M1Params(lookbacks=(a, b, c)) for a in GRID_SHORT for b in GRID_MID for c in GRID_LONG]


# C1 grid: three points of the card's sensitivity ranges for the three rules that most
# change which breakouts are taken and how long they are held (strategy card C1, v1).
C1_SQUEEZE = (0.10, 0.20, 0.35)
C1_VOLUME = (1.2, 1.5, 2.5)
C1_TRAIL = (2.0, 3.0, 4.0)


def _c1_grid() -> list[C1Params]:
    return [
        C1Params(squeeze_pct=q, volume_mult=v, trail_atr=t)
        for q in C1_SQUEEZE
        for v in C1_VOLUME
        for t in C1_TRAIL
    ]


# M2 grid: three points of the card's ranges for the score window, how many coins to hold
# (tolerance = N + 2) and the BTC regime average (strategy card M2, v1).
M2_LOOKBACK = (14, 28, 56)
M2_TOP = (2, 3, 5)
M2_REGIME = (50, 100, 200)


def _m2_grid() -> list[M2Params]:
    return [
        M2Params(lookback=lb, top_n=n, keep_rank=n + 2, regime_window=r)
        for lb in M2_LOOKBACK
        for n in M2_TOP
        for r in M2_REGIME
    ]


# C2 grid: three points of the card's ranges for how stretched the drop must be, how much
# the open interest must fall in 24 hours and the maximum holding time (strategy card C2, v1).
C2_Z = (2.0, 2.5, 3.0)
C2_OI_DROP = (0.03, 0.05, 0.10)
C2_MAX_BARS = (6, 12, 24)


def _c2_grid() -> list[C2Params]:
    return [
        C2Params(z_entry=z, oi_drop=d, max_bars=b)
        for z in C2_Z
        for d in C2_OI_DROP
        for b in C2_MAX_BARS
    ]


def _c2_label(p: C2Params) -> str:
    return (
        f"{pt(p.z_entry, 1)} desvios, open interest -{pt(p.oi_drop * 100, 0)}%,"
        f" até {p.max_bars} velas"
    )


# M4 grid: three points of the card's ranges for the trend average, the funding window and
# the protective exit (strategy card M4, v1).
M4_TREND = (30, 50, 100)
M4_FUNDING_DAYS = (1, 3, 7)
M4_STOP_ATR = (2, 3, 4)


def _m4_grid() -> list[M4Params]:
    return [
        M4Params(trend_window=w, funding_days=f, stop_atr=Decimal(a))
        for w in M4_TREND
        for f in M4_FUNDING_DAYS
        for a in M4_STOP_ATR
    ]


def _m4_label(p: M4Params) -> str:
    return (
        f"média {p.trend_window} dias, funding de {p.funding_days} dias, proteção {p.stop_atr} ATR"
    )


# M3 grid: three points of the card's ranges for the average window, how far below it to buy
# and the maximum holding time (strategy card M3, v1).
M3_WINDOW = (30, 60, 120)
M3_Z_ENTRY = (-1.5, -2.0, -2.5)
M3_MAX_DAYS = (15, 30, 60)


def _m3_grid() -> list[M3Params]:
    return [
        M3Params(window=w, z_entry=z, max_days=d)
        for w in M3_WINDOW
        for z in M3_Z_ENTRY
        for d in M3_MAX_DAYS
    ]


def _m3_label(p: M3Params) -> str:
    return f"média {p.window} dias, {pt(p.z_entry, 1)} desvios, até {p.max_days} dias"


def _m2_label(p: M2Params) -> str:
    return f"placar {p.lookback} dias, {p.top_n} moedas, regime {p.regime_window} dias"


def _ann(sr: float) -> str:
    return pt(sr * math.sqrt(365))


def _registry_sharpes(name: str) -> tuple[dict[str, int], list[float]]:
    """Recorded trials of every strategy (rule of 16/12: luck tests count all attempts of
    the project together) and this strategy's recorded Sharpes."""
    entries = verify_registry(data_dir() / "research")
    values = [registry_metric(e, "sharpe") for e in entries if e["strategy"] == name]
    counts = registry_attempts(entries)
    return counts, [v / math.sqrt(365) for v in values if v is not None]


def _other_trials(name: str, counts: dict[str, int]) -> int:
    """Trials of every other idea: what the registry recorded or, when larger, the size of
    the grid its validation ran (those variations were tried too)."""
    grids = {sid: size() for sid, size in _VALIDATED_GRIDS.items()}
    return sum(
        max(counts.get(sid, 0), grids.get(sid, 0))
        for sid in set(counts) | set(grids)
        if sid != name
    )


@dataclass(frozen=True)
class _Validation:
    """What ``research validate`` needs to know about one strategy."""

    label: str
    strategy_id: str
    grid_text: str
    default_text: str
    picks: list[str]
    rets: list[float]
    times: list[datetime]
    matrix: list[list[float]]
    default: int
    first_day: datetime
    last_day: datetime


def _engine_run(
    strategy: Strategy, insts: list[str], interval: BarInterval, t0: datetime, t1: datetime
) -> list[EquityPoint]:
    project = load_config(DEFAULT_CONFIG)
    rules = for_history(latest_symbol_rules())
    loaded, migrations = _migrations(insts, interval, t0, t1, rules)
    result = run_strategy(
        strategy,
        source=HistoricalBarSource(loaded, interval, t0, t1),
        rules=rules,
        costs=CostModel(load_fee_schedule(DEFAULT_FEES)),
        sizing=SizingConfig.from_project(project),
        limits=RiskLimits.from_project(project),
        capital=Decimal(4000),
        migrations=migrations,
    )
    return result.curve


def _validate_m1(insts: list[str], t0: datetime, t1: datetime) -> _Validation:
    curve = _engine_run(M1Trend(), insts, BarInterval.D1, t0, t1)
    grid = _m1_grid()
    warm = max(g.warmup for g in grid)
    frame = HistoricalBarSource(insts, BarInterval.D1, t0 - timedelta(days=warm), t1).frame()
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    side = float(costs.estimate(insts[0].split(":")[1], Decimal(1000)).total / 1000)
    times, matrix = screen_matrix(frame, grid, side, t0)
    return _Validation(
        label="M1",
        strategy_id="m1-trend",
        grid_text=(
            f"{len(grid)} variações de janelas (curtas {'/'.join(map(str, GRID_SHORT))}, médias"
            f" {'/'.join(map(str, GRID_MID))}, longas {'/'.join(map(str, GRID_LONG))} dias;"
            " calculadas pela triagem)"
        ),
        default_text="(20,60,120)",
        picks=[",".join(str(n) for n in g.lookbacks) for g in grid],
        rets=period_returns(daily_points(curve)),
        times=times,
        matrix=matrix,
        default=next(i for i, g in enumerate(grid) if g.lookbacks == M1Params().lookbacks),
        first_day=curve[0].time,
        last_day=curve[-1].time,
    )


def _c1_label(p: C1Params) -> str:
    return (
        f"compressão {pt(p.squeeze_pct * 100, 0)}%, volume {pt(p.volume_mult, 1)}x,"
        f" saída {pt(p.trail_atr, 0)} ATR"
    )


def _validate_c1(insts: list[str], t0: datetime, t1: datetime) -> _Validation:
    grid = _c1_grid()
    days = [daily_points(_engine_run(C1Breakout(g), insts, BarInterval.H4, t0, t1)) for g in grid]
    default = grid.index(C1Params())
    columns = [period_returns(d) for d in days]
    return _Validation(
        label="C1",
        strategy_id="c1-breakout",
        grid_text=(
            f"{len(grid)} variações (compressão {'/'.join(pt(q * 100, 0) for q in C1_SQUEEZE)}%,"
            f" volume {'/'.join(pt(v, 1) for v in C1_VOLUME)}x, saída móvel"
            f" {'/'.join(pt(t, 0) for t in C1_TRAIL)} ATR; cada uma rodada no simulador completo)"
        ),
        default_text=f"({_c1_label(C1Params())})",
        picks=[_c1_label(g) for g in grid],
        rets=columns[default],
        times=[p.time for p in days[default][1:]],
        matrix=[list(r) for r in zip(*columns, strict=True)],
        default=default,
        first_day=days[default][0].time - timedelta(seconds=1),  # a 00:00 close ends the day
        last_day=days[default][-1].time - timedelta(seconds=1),
    )


def _dsr_lines(v: _Validation) -> tuple[list[str], bool]:
    rets = v.rets
    grid_sharpes = [moments([row[j] for row in v.matrix])[0] for j in range(len(v.picks))]
    sr, skew, kurt = moments(rets)
    counts, past = _registry_sharpes(v.strategy_id)
    own = max(counts.get(v.strategy_id, 0), len(grid_sharpes), 1)
    others = _other_trials(v.strategy_id, counts)
    trials = own + others
    pool = past if len(past) >= 2 else grid_sharpes
    mean = sum(pool) / len(pool)
    variance = sum((x - mean) ** 2 for x in pool) / (len(pool) - 1)
    dsr = deflated_sharpe(
        sr, trials=trials, trial_variance=variance, n_obs=len(rets), skew=skew, kurtosis=kurt
    )
    psr = probabilistic_sharpe(sr, 0.0, len(rets), skew, kurt)
    verdict = "passa (acima de 95%)" if dsr >= 0.95 else "NÃO passa (precisa de 95%)"
    return [
        "1) Sharpe corrigido pelo número de tentativas (Deflated Sharpe)",
        f"   Sharpe da {v.label} no simulador: {_ann(sr)} ao ano, em {len(rets)} dias",
        f"   Chance de o Sharpe verdadeiro ser maior que zero, sem correção: {pt(psr * 100, 1)}%",
        f"   Tentativas consideradas: {trials}, todas as ideias do projeto somadas (desta"
        f" estratégia: {own}; outras ideias, com as variações das validações: {others}),"
        " para não ser otimista",
        f"   Corrigindo pelas tentativas: {pt(dsr * 100, 1)}% -> {verdict}",
    ], dsr >= 0.95


def _pbo_lines(v: _Validation) -> tuple[list[str], bool]:
    res = pbo(v.matrix, partitions=10)
    verdict = "baixo (bom)" if res.pbo < 0.2 else "ALTO: escolher a melhor variação é quase sorte"
    return [
        "2) Probabilidade de sobreajuste (PBO)",
        f"   {v.grid_text}, {res.splits} divisões do período em duas metades",
        f"   Em {pt(res.pbo * 100, 0)}% das divisões, a melhor variação da 1ª metade ficou na"
        f" metade de baixo da 2ª -> {verdict}",
    ], res.pbo < 0.2


def _walk_forward_lines(v: _Validation) -> list[str]:
    title = (
        "3) Walk-forward (escolhe a melhor variação nos 365 dias anteriores e usa nos 90 seguintes)"
    )
    try:
        wf = walk_forward_select(v.matrix, train=365, test=90)
    except ValueError:
        return [title, "   período curto demais: são precisos pelo menos 455 dias"]
    tested = [t for s in wf.splits for t in s.test]
    fixed = [v.matrix[t][v.default] for t in tested]
    picks = "; ".join(
        f"{v.times[s.test[0]]:%Y-%m-%d}: {v.picks[c]}"
        for s, c in zip(wf.splits, wf.choices, strict=True)
    )
    first = v.times[wf.splits[0].test[0]]
    where = "na triagem (peso igual)" if v.label == "M1" else "no simulador"
    return [
        title,
        f"   Medido de {first:%Y-%m-%d} em diante (o primeiro ano serve só para escolher), {where},"
        " por isso não bate com o Sharpe do item 1",
        "   Sharpe fora da amostra escolhendo sempre a melhor do passado:"
        f" {_ann(moments(wf.returns)[0])}",
        f"   Sharpe no mesmo período mantendo a {v.label} configurada {v.default_text}:"
        f" {_ann(moments(fixed)[0])}",
        f"   Escolhas: {picks}",
    ]


def _bootstrap_lines(v: _Validation) -> list[str]:
    boot = block_bootstrap(v.rets, block=20, paths=2000, seed=1)
    q = boot.quantile
    return [
        f"4) Monte Carlo em blocos de 20 dias (2.000 histórias alternativas da {v.label})",
        f"   Retorno total: 5% das histórias abaixo de {pt(q(boot.total_returns, 0.05) * 100, 1)}%,"
        f" mediana {pt(q(boot.total_returns, 0.5) * 100, 1)}%,"
        f" 5% acima de {pt(q(boot.total_returns, 0.95) * 100, 1)}%",
        f"   Pior queda: mediana {pt(q(boot.max_drawdowns, 0.5) * 100, 1)}%; em 5% das histórias"
        f" passa de {pt(q(boot.max_drawdowns, 0.95) * 100, 1)}%",
    ]


def _validate_m2(_insts: list[str], t0: datetime, t1: datetime) -> _Validation:
    months, insts = _m2_universe(t0, t1)
    grid = _m2_grid()
    days = [
        daily_points(
            _engine_run(M2Momentum(universe=months, params=g), insts, BarInterval.D1, t0, t1)
        )
        for g in grid
    ]
    default = grid.index(M2Params())
    columns = [period_returns(d) for d in days]
    return _Validation(
        label="M2",
        strategy_id="m2-momentum",
        grid_text=(
            f"{len(grid)} variações (placar {'/'.join(map(str, M2_LOOKBACK))} dias,"
            f" {'/'.join(map(str, M2_TOP))} moedas, regime {'/'.join(map(str, M2_REGIME))} dias;"
            " cada uma rodada no simulador completo)"
        ),
        default_text=f"({_m2_label(M2Params())})",
        picks=[_m2_label(g) for g in grid],
        rets=columns[default],
        times=[p.time for p in days[default][1:]],
        matrix=[list(r) for r in zip(*columns, strict=True)],
        default=default,
        first_day=days[default][0].time - timedelta(seconds=1),
        last_day=days[default][-1].time - timedelta(seconds=1),
    )


def _validate_c2(_insts: list[str], t0: datetime, t1: datetime) -> _Validation:
    months, insts = _m2_universe(t0, t1)
    positioning = _stored_positioning(insts)
    grid = _c2_grid()
    days = [
        daily_points(
            _engine_run(
                C2Reversion(positioning=positioning, universe=months, params=g),
                insts,
                BarInterval.H4,
                t0,
                t1,
            )
        )
        for g in grid
    ]
    default = grid.index(C2Params())
    columns = [period_returns(d) for d in days]
    return _Validation(
        label="C2",
        strategy_id="c2-reversion",
        grid_text=(
            f"{len(grid)} variações ({'/'.join(pt(z, 1) for z in C2_Z)} desvios, open interest"
            f" -{'/'.join(pt(d * 100, 0) for d in C2_OI_DROP)}%,"
            f" até {'/'.join(map(str, C2_MAX_BARS))} velas; cada uma rodada no simulador"
            " completo)"
        ),
        default_text=f"({_c2_label(C2Params())})",
        picks=[_c2_label(g) for g in grid],
        rets=columns[default],
        times=[p.time for p in days[default][1:]],
        matrix=[list(r) for r in zip(*columns, strict=True)],
        default=default,
        first_day=days[default][0].time - timedelta(seconds=1),
        last_day=days[default][-1].time - timedelta(seconds=1),
    )


def _validate_m4(_insts: list[str], t0: datetime, t1: datetime) -> _Validation:
    months, insts = _m2_universe(t0, t1)
    funding = _stored_positioning(insts)
    grid = _m4_grid()
    days = [
        daily_points(
            _engine_run(
                M4Squeeze(funding=funding, universe=months, params=g),
                insts,
                BarInterval.D1,
                t0,
                t1,
            )
        )
        for g in grid
    ]
    default = grid.index(M4Params())
    columns = [period_returns(d) for d in days]
    return _Validation(
        label="M4",
        strategy_id="m4-squeeze",
        grid_text=(
            f"{len(grid)} variações (média {'/'.join(map(str, M4_TREND))} dias, funding de"
            f" {'/'.join(map(str, M4_FUNDING_DAYS))} dias, proteção"
            f" {'/'.join(map(str, M4_STOP_ATR))} ATR; cada uma rodada no simulador completo)"
        ),
        default_text=f"({_m4_label(M4Params())})",
        picks=[_m4_label(g) for g in grid],
        rets=columns[default],
        times=[p.time for p in days[default][1:]],
        matrix=[list(r) for r in zip(*columns, strict=True)],
        default=default,
        first_day=days[default][0].time - timedelta(seconds=1),
        last_day=days[default][-1].time - timedelta(seconds=1),
    )


def _validate_m3(_insts: list[str], t0: datetime, t1: datetime) -> _Validation:
    months, insts = _m2_universe(t0, t1)
    grid = _m3_grid()
    days = [
        daily_points(
            _engine_run(M3Relative(universe=months, params=g), insts, BarInterval.D1, t0, t1)
        )
        for g in grid
    ]
    default = grid.index(M3Params())
    columns = [period_returns(d) for d in days]
    return _Validation(
        label="M3",
        strategy_id="m3-relative",
        grid_text=(
            f"{len(grid)} variações (média {'/'.join(map(str, M3_WINDOW))} dias,"
            f" {'/'.join(pt(z, 1) for z in M3_Z_ENTRY)} desvios,"
            f" até {'/'.join(map(str, M3_MAX_DAYS))} dias; cada uma rodada no simulador completo)"
        ),
        default_text=f"({_m3_label(M3Params())})",
        picks=[_m3_label(g) for g in grid],
        rets=columns[default],
        times=[p.time for p in days[default][1:]],
        matrix=[list(r) for r in zip(*columns, strict=True)],
        default=default,
        first_day=days[default][0].time - timedelta(seconds=1),
        last_day=days[default][-1].time - timedelta(seconds=1),
    )


# M5 grid: three points of the card's ranges for the trend average, the stablecoin window
# and the MVRV entry cap (strategy card M5, v1).
M5_TREND = (30, 50, 100)
M5_STABLE_DAYS = (14, 30, 60)
M5_ENTRY_PCT = (70.0, 80.0, 90.0)


def _m5_grid() -> list[M5Params]:
    return [
        M5Params(trend_window=w, stable_days=d, entry_pct=q)
        for w in M5_TREND
        for d in M5_STABLE_DAYS
        for q in M5_ENTRY_PCT
    ]


def _m5_label(p: M5Params) -> str:
    return (
        f"média {p.trend_window} dias, stablecoins em {p.stable_days} dias,"
        f" MVRV até o percentil {pt(p.entry_pct, 0)}"
    )


def _validate_m5(insts: list[str], t0: datetime, t1: datetime) -> _Validation:
    macro = _stored_macro()
    grid = _m5_grid()
    days = [
        daily_points(_engine_run(M5Liquidity(macro=macro, params=g), insts, BarInterval.D1, t0, t1))
        for g in grid
    ]
    default = grid.index(M5Params())
    columns = [period_returns(d) for d in days]
    return _Validation(
        label="M5",
        strategy_id="m5-liquidity",
        grid_text=(
            f"{len(grid)} variações (média {'/'.join(map(str, M5_TREND))} dias, stablecoins em"
            f" {'/'.join(map(str, M5_STABLE_DAYS))} dias, MVRV até o percentil"
            f" {'/'.join(pt(q, 0) for q in M5_ENTRY_PCT)}; cada uma rodada no simulador completo)"
        ),
        default_text=f"({_m5_label(M5Params())})",
        picks=[_m5_label(g) for g in grid],
        rets=columns[default],
        times=[p.time for p in days[default][1:]],
        matrix=[list(r) for r in zip(*columns, strict=True)],
        default=default,
        first_day=days[default][0].time - timedelta(seconds=1),
        last_day=days[default][-1].time - timedelta(seconds=1),
    )


_VALIDATORS: dict[str, Callable[[list[str], datetime, datetime], _Validation]] = {
    "m1": _validate_m1,
    "c1": _validate_c1,
    "m2": _validate_m2,
    "c2": _validate_c2,
    "m4": _validate_m4,
    "m3": _validate_m3,
    "m5": _validate_m5,
}
# strategy id -> size of the grid its validation runs (counted as trials of the project)
_VALIDATED_GRIDS: dict[str, Callable[[], int]] = {
    "m1-trend": lambda: len(_m1_grid()),
    "c1-breakout": lambda: len(_c1_grid()),
    "m2-momentum": lambda: len(_m2_grid()),
    "c2-reversion": lambda: len(_c2_grid()),
    "m4-squeeze": lambda: len(_m4_grid()),
    "m3-relative": lambda: len(_m3_grid()),
    "m5-liquidity": lambda: len(_m5_grid()),
}

_GRID_SIZES: dict[str, Callable[[], int]] = {
    "c1": lambda: len(_c1_grid()),
    "m2": lambda: len(_m2_grid()),
    "c2": lambda: len(_c2_grid()),
    "m4": lambda: len(_m4_grid()),
    "m3": lambda: len(_m3_grid()),
    "m5": lambda: len(_m5_grid()),
}


@research_app.command("validate")
def research_validate(
    name: str = typer.Option(
        "m1",
        "--strategy",
        help="Estratégia: m1, c1, m2, c2, m4 ou m3 (as quatro últimas usam o universo do mês)",
    ),
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", help="Pares separados por vírgula"),
    start: str = typer.Option("2023-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
) -> None:
    """Validação de uma estratégia: o resultado é estratégia de verdade ou sorte?"""
    validator = _VALIDATORS.get(name)
    if validator is None:
        typer.echo(f"ERRO: estratégia desconhecida '{name}'. Disponíveis: {', '.join(_VALIDATORS)}")
        raise typer.Exit(code=1)
    first, last = _parse_month(start), _parse_month(end)
    t0 = datetime(first.year, first.month, 1, tzinfo=UTC)
    t1 = datetime(last.year + last.month // 12, last.month % 12 + 1, 1, tzinfo=UTC)
    insts = [instrument_id(EXCHANGE, p.strip().upper()) for p in symbols.split(",") if p.strip()]
    if name in _GRID_SIZES:
        size = _GRID_SIZES[name]()
        typer.echo(
            f"Rodando as {size} variações da {name.upper()} no simulador completo;"
            " pode levar alguns minutos."
        )
    try:
        v = validator(insts, t0, t1)
    except (MissingDataError, ValueError, RegistryError) as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    candles = "velas de 4h, medida por dia" if name in ("c1", "c2") else "velas diárias"
    typer.echo(
        f"Validação da {v.label}, {v.first_day:%Y-%m-%d} a {v.last_day:%Y-%m-%d} UTC ({candles})"
    )
    dsr, dsr_ok = _dsr_lines(v)
    pbo_block, pbo_ok = _pbo_lines(v)
    for block in (dsr, pbo_block, _walk_forward_lines(v), _bootstrap_lines(v)):
        typer.echo("")
        for line in block:
            typer.echo(line)
    typer.echo("")
    if dsr_ok and pbo_ok:
        typer.echo(
            f"Conclusão: a {v.label} passou nas duas provas principais (Sharpe corrigido e PBO)."
        )
    else:
        typer.echo(
            f"Conclusão: a {v.label} ainda NÃO tem evidência suficiente de que o resultado não é"
            f" sorte (Sharpe corrigido: {'passa' if dsr_ok else 'não passa'};"
            f" sobreajuste: {'baixo' if pbo_ok else 'alto'}). Não vale aumentar o risco com base"
            " neste histórico."
        )
    typer.echo(
        "Nada aqui muda a configuração nem conta como nova tentativa: só mede o que já foi testado."
    )


@backtest_app.command("l2")
def backtest_l2(
    start: str = typer.Option("2023-01", help="Primeiro mês de aporte, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    capital: str = typer.Option("1000", help="Total a aportar em USDT, dividido pelos meses"),
) -> None:
    """Estratégia L2 (DCA inteligente) comparada com o DCA comum, com o mesmo dinheiro."""
    t0, t1 = _period(start, end)
    params_l2 = L2Params()
    btc = [instrument_id(EXCHANGE, "BTCUSDT")]
    source = HistoricalBarSource(btc, BarInterval.D1, t0 - timedelta(days=params_l2.window), t1)
    rules = latest_symbol_rules()
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    try:
        res = run_l2(
            source=source, rules=rules, costs=costs, capital=Decimal(capital), invest_from=t0
        )
        dca = run_benchmark(
            Benchmark.DCA_BTC,
            source=HistoricalBarSource(btc, BarInterval.D1, t0, t1),
            rules=rules,
            costs=costs,
            capital=Decimal(capital),
        )
    except (MissingDataError, ValueError) as exc:
        typer.echo(f"ERRO: {exc}.")
        typer.echo("Rode antes: ci data download BTCUSDT --interval 1d (começando 7 meses antes)")
        raise typer.Exit(code=1) from exc
    _l2_report(res, dca)
    params = {
        "estratégia": "l2-smart-dca v1",
        "par": "BTCUSDT",
        "intervalo": "1d",
        "início": start,
        "fim": end,
        "capital": capital,
        "média": f"{params_l2.window} dias",
        "faixas do Mayer": " / ".join(
            f"< {pt(b, 1)}: {pt(float(m), 1)}x" for b, m in params_l2.bands
        )
        + " / acima: 0x e vende 10%",
    }
    page, trials = _save_flow_run(
        "l2-smart-dca", "Estratégia L2 (DCA inteligente): BTCUSDT", params, res.result, source
    )
    typer.echo("")
    typer.echo(f"Relatório: {page}")
    typer.echo(f"Registro de experimentos: tentativa nº {trials} de 'l2-smart-dca'")
    if res.result.same_bar_fills or res.result.ledger.reconcile():
        raise typer.Exit(code=2)


def _l2_report(res: L2Result, dca: BenchmarkResult) -> None:
    bought: dict[tuple[int, int], Decimal] = {}
    for f in res.result.fills:
        if f.side is OrderSide.BUY:
            key = (f.event_time.year, f.event_time.month)
            bought[key] = bought.get(key, Decimal(0)) + f.notional
    monthly = res.result.deposited / len(res.decisions) if res.decisions else Decimal(1)
    typer.echo(
        "Mês      Mayer   Regra  Comprado de fato  Efetivo  Venda"
        "   (Efetivo = comprado ÷ aporte do mês. Bem menor que a regra = faltou caixa;"
        " 0,95x a 0,99x é só taxa, reserva de 2% e arredondamento da quantidade)"
    )
    for d in res.decisions:
        mayer = "   n/d" if d.mayer is None else f"{pt(d.mayer, 3):>6}"
        sell = f"{pt(float(d.sell_fraction) * 100, 0)}% do BTC" if d.sell_fraction else "-"
        spent = bought.get((d.time.year, d.time.month), Decimal(0))
        typer.echo(
            f"{d.time:%Y-%m}  {mayer}  {pt(float(d.multiplier), 1) + 'x':>6}"
            f"  {pt(float(spent)) + ' USDT':>16}  {pt(float(spent / monthly), 2) + 'x':>7}  {sell}"
        )
    total = sum(bought.values(), Decimal(0))
    typer.echo(
        f"Total comprado: {pt(float(total))} USDT de {pt(float(res.result.deposited))} USDT"
        " aportados (a diferença são as taxas e o que ficou em caixa)."
    )
    typer.echo("")
    typer.echo(f"{'':<28}{'Aportado':>11}{'Final':>11}{'XIRR':>8}{'TWR ao ano':>12}{'Queda':>8}")
    for label, r in (("L2 (DCA inteligente)", res.result), ("DCA comum", dca)):
        eq = equity_metrics(r.curve)
        money = xirr(investor_cashflows(r.curve))
        typer.echo(
            f"{label:<28}{pt(float(r.deposited)):>11}{pt(r.curve[-1].equity):>11}"
            f"{'n/d' if money is None else pt(money * 100, 1) + '%':>8}"
            f"{pt(eq.cagr * 100, 1) + '%':>12}{pt(eq.max_drawdown.depth * 100, 1) + '%':>8}"
        )
    typer.echo(
        "O TWR mede cada dólar enquanto ficou aplicado (por isso parece alto); o seu dinheiro"
        " rendeu o que mostra o XIRR e a diferença entre aportado e final."
    )
    typer.echo(
        "Esta L2 não tem dinheiro extra: cada mês entra só o aporte do mês, então só consegue"
        " comprar mais que 1x se meses caros tiverem guardado caixa antes."
    )
    cash = res.result.ledger.cash
    typer.echo(
        f"Dinheiro ainda parado em USDT no fim (L2): {pt(float(cash))} USDT. XIRR = retorno por"
        " dinheiro aportado, levando em conta quando cada aporte entrou: é a medida principal"
        " para estratégias de aporte."
    )


L1_TARGETS = (Decimal("0.16"), Decimal("0.175"), Decimal("0.19"))
L1_LOWERS = (Decimal("0.125"), Decimal("0.14"), Decimal("0.15"))
L1_SHARPE_GAP = 0.10  # card: abandon if the Sharpe is this much below the monthly rule


@dataclass(frozen=True)
class _L1Row:
    label: str
    result: BenchmarkResult
    rebalances: int | None = None


def _sharpe(result: BenchmarkResult) -> float | None:
    return equity_metrics(result.curve).sharpe


def _l1_table(rows: list[_L1Row]) -> None:
    typer.echo(
        f"{'':<37}{'Sharpe':>7}{'Ao ano':>8}{'Queda':>8}{'Ordens':>8}{'Rebal.':>8}"
        f"{'Taxas USDT':>11}"
    )
    for row in rows:
        eq = equity_metrics(row.result.curve)
        sharpe = "n/d" if eq.sharpe is None else pt(eq.sharpe, 2)
        rebal = "-" if row.rebalances is None else str(row.rebalances)
        typer.echo(
            f"{row.label:<37}{sharpe:>7}{pt(eq.cagr * 100, 1) + '%':>8}"
            f"{pt(eq.max_drawdown.depth * 100, 1) + '%':>8}{len(row.result.fills):>8}"
            f"{rebal:>8}{pt(float(row.result.ledger.fees_quote)):>11}"
        )


def _l1_period(
    t0: datetime, t1: datetime, capital: Decimal, label: str
) -> tuple[L1Run, L1Run, bool]:
    """Print one period and return (L1, monthly, passed the card's criteria)."""
    rules = latest_symbol_rules()
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    pair = [instrument_id(EXCHANGE, s) for s in ("BTCUSDT", "ETHUSDT")]
    src = HistoricalBarSource(pair, BarInterval.D1, t0, t1)
    l1 = run_l1(source=src, rules=rules, costs=costs, capital=capital)
    monthly = run_monthly(source=src, rules=rules, costs=costs, capital=capital)
    benches = [
        _L1Row(
            b.label,
            run_benchmark(
                b,
                source=HistoricalBarSource(
                    list(instruments_for(b, EXCHANGE)), BarInterval.D1, t0, t1
                ),
                rules=rules,
                costs=costs,
                capital=capital,
            ),
        )
        for b in (Benchmark.BUY_AND_HOLD_BTC, Benchmark.FIFTY_FIFTY)
    ]
    typer.echo(f"{label}: {t0:%d/%m/%Y} a {t1 - timedelta(days=1):%d/%m/%Y}")
    _l1_table(
        [
            _L1Row("L1 (bandas 15% a 20%)", l1.result, len(l1.stats.triggers)),
            _L1Row("Mesmos pesos, todo mês", monthly.result, monthly.result.rebalances - 1),
            *benches,
        ]
    )
    s_l1, s_m = _sharpe(l1.result), _sharpe(monthly.result)
    sharpe_ok = s_l1 is not None and s_m is not None and s_l1 >= s_m - L1_SHARPE_GAP
    fewer = len(l1.result.fills) < len(monthly.result.fills)
    typer.echo(
        f"  Sharpe da L1 {'não fica' if sharpe_ok else 'FICA'} mais de"
        f" {pt(L1_SHARPE_GAP, 2)} abaixo do mensal;"
        f" a L1 {'opera menos' if fewer else 'NÃO opera menos'}"
        f" ({len(l1.result.fills)} ordens contra {len(monthly.result.fills)})."
    )
    for name, st in (("L1", l1.stats), ("mensal", monthly.stats)):
        typer.echo(
            f"  Peso de uma moeda ({name}): maior visto {pt(float(st.max_weight) * 100, 1)}%;"
            f" {st.days_above_cap} de {st.days} fechamentos acima de 20%."
        )
    typer.echo(
        "  (O peso sobe sozinho quando o preço sobe; a L1 corrige na abertura seguinte,"
        " o mensal só no começo do mês.)"
    )
    typer.echo("")
    return l1, monthly, sharpe_ok and fewer


def _l1_sensitivity(
    t0: datetime, t1: datetime, capital: Decimal, data: str, start: str, end: str
) -> int:
    """Grid of the card's ranges; every variation looked at is one registry attempt."""
    rules = latest_symbol_rules()
    costs = CostModel(load_fee_schedule(DEFAULT_FEES))
    pair = [instrument_id(EXCHANGE, s) for s in ("BTCUSDT", "ETHUSDT")]
    src = HistoricalBarSource(pair, BarInterval.D1, t0, t1)
    typer.echo(
        "Sensibilidade (período inteiro): Sharpe e ordens da L1 com outros alvos e bandas,"
        " contra o mensal com o mesmo alvo"
    )
    typer.echo(
        f"{'Alvo':>6}{'Banda inf.':>11}{'Sharpe L1':>11}{'Mensal':>8}{'Ordens L1':>11}{'Mensal':>8}"
    )
    v1 = L1Params()
    trials = 0
    for target in L1_TARGETS:
        monthly = run_monthly(source=src, rules=rules, costs=costs, capital=capital, target=target)
        s_m = _sharpe(monthly.result)
        for lower in L1_LOWERS:
            params = L1Params(target=target, lower=lower)
            res = run_l1(source=src, rules=rules, costs=costs, capital=capital, params=params)
            s = _sharpe(res.result)
            typer.echo(
                f"{pt(float(target) * 100, 1) + '%':>6}{pt(float(lower) * 100, 1) + '%':>11}"
                f"{'n/d' if s is None else pt(s, 2):>11}{'n/d' if s_m is None else pt(s_m, 2):>8}"
                f"{len(res.result.fills):>11}{len(monthly.result.fills):>8}"
            )
            if params == v1:
                continue  # recorded with its report below
            trials = record_run(
                Entry(
                    recorded_at=SystemClock().now(),
                    strategy="l1-core",
                    params=_l1_params(start, end, capital, params),
                    status="ok",
                    fingerprints={"data_hash": data},
                    metrics={"sharpe": s, "trades": len(res.result.fills)},
                ),
                data_dir() / "research",
            )
    typer.echo("")
    return trials


def _l1_params(start: str, end: str, capital: Decimal, params: L1Params) -> dict[str, str]:
    return {
        "estratégia": "l1-core v1",
        "pares": "BTCUSDT,ETHUSDT",
        "intervalo": "1d",
        "início": start,
        "fim": end,
        "capital": str(capital),
        "alvo": f"{params.target}",
        "banda inferior": f"{params.lower}",
        "banda superior": f"{params.upper}",
    }


@backtest_app.command("l1")
def backtest_l1(
    start: str = typer.Option("2020-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    half: str = typer.Option("2023-07", "--metade", help="Início da metade final, AAAA-MM"),
    capital: str = typer.Option("400", help="Capital da subcarteira em USDT"),
) -> None:
    """Estratégia L1 (BTC e ETH com bandas) contra os mesmos pesos todo mês e as referências."""
    t0, t1 = _period(start, end)
    h0, _ = _period(half, end)
    money = Decimal(capital)
    typer.echo(
        "L1: 17,5% em BTC, 17,5% em ETH e o resto em USDT. Só rebalanceia quando uma moeda"
        " passa de 20% ou cai abaixo de 15% (Rebal. = vezes que isso aconteceu)."
    )
    typer.echo(
        "Comparação justa: os mesmos pesos ajustados todo mês. Comprar e segurar BTC e o"
        " 50/50 ficam 100% investidos: mostram o que a regra de 20% por moeda troca."
    )
    typer.echo("")
    try:
        full_l1, _, full_ok = _l1_period(t0, t1, money, "Período inteiro")
        _, _, half_ok = _l1_period(h0, t1, money, "Metade final")
        pair = [instrument_id(EXCHANGE, s) for s in ("BTCUSDT", "ETHUSDT")]
        source = HistoricalBarSource(pair, BarInterval.D1, t0, t1)
        data = data_hash(_bars_bytes(source))
        grid = _l1_sensitivity(t0, t1, money, data, start, end)
    except (MissingDataError, ValueError) as exc:
        typer.echo(f"ERRO: {exc}.")
        typer.echo("Rode antes: ci data download BTCUSDT e ETHUSDT --interval 1d")
        raise typer.Exit(code=1) from exc
    if full_ok and half_ok:
        typer.echo(
            "Conclusão: a L1 passou nos critérios da ficha (mesmo risco e retorno do mensal,"
            " operando menos) nos dois períodos."
        )
    else:
        typer.echo(
            "Conclusão: a L1 NÃO passou nos critérios da ficha; pela regra escrita antes do"
            " teste, ela deve ser abandonada ou reformulada."
        )
    page, trials = _save_flow_run(
        "l1-core",
        "Estratégia L1 (BTC e ETH com bandas)",
        _l1_params(start, end, money, L1Params()),
        full_l1.result,
        source,
    )
    typer.echo(f"Relatório: {page}")
    typer.echo(
        f"Registro de experimentos: 'l1-core' soma {max(trials, grid)} tentativas"
        f" (a versão 1 e as {len(L1_TARGETS) * len(L1_LOWERS) - 1} variações da sensibilidade)."
    )
    if full_l1.result.same_bar_fills or full_l1.result.ledger.reconcile():
        raise typer.Exit(code=2)


FEATURE_LABELS: dict[str, tuple[str, str]] = {
    "ret_1d": ("Variação do preço em 1 dia", "pct"),
    "ret_7d": ("Variação do preço em 7 dias", "pct"),
    "ret_30d": ("Variação do preço em 30 dias", "pct"),
    "ret_90d": ("Variação do preço em 90 dias", "pct"),
    "sma50_gap": ("Distância da média de 50 dias", "pct"),
    "sma200_gap": ("Distância da média de 200 dias", "pct"),
    "sma50_slope": ("Inclinação da média de 50 (5 dias)", "pct"),
    "donchian20": ("Posição no canal de 20 dias (0 = mínima, 1 = máxima)", "num"),
    "adx14": ("Força da tendência, ADX (acima de 25 = forte)", "num"),
    "vol_cc30": ("Volatilidade de 30 dias, fechamentos (ao ano)", "pct"),
    "vol_park30": ("Volatilidade de 30 dias, máx./mín. (ao ano)", "pct"),
    "vol_gk30": ("Volatilidade de 30 dias, Garman-Klass (ao ano)", "pct"),
    "atr14_pct": ("Oscilação média diária, ATR de 14 (% do preço)", "pct"),
    "bb_width20": ("Largura das bandas de Bollinger de 20", "pct"),
    "squeeze_rank120": ("Bandas estreitas? 0 = as mais estreitas em 120 dias, 1 = largas", "num"),
    "taker_buy7": ("Compras a mercado nos últimos 7 dias (% do volume)", "pct"),
    "fear_greed": ("Índice de Medo e Ganância (0 = medo extremo, 100 = ganância)", "int"),
    "stablecoins_30d": ("Dinheiro em stablecoins, variação em 30 dias", "pct"),
    "mvrv": ("MVRV (1 = preço igual ao que os donos pagaram, em média)", "num"),
    "exchange_netflow_30d": ("Moedas entrando menos saindo das corretoras, 30 dias", "pct"),
}


def _feature_history(day: str, symbols: str) -> tuple[list[str], list[str], list[FeatureRow]]:
    """Every daily feature row up to ``day`` (default: the last stored day), in time order."""
    pairs = [p.strip().upper() for p in symbols.split(",") if p.strip()]
    insts = [instrument_id(EXCHANGE, p) for p in pairs]
    try:
        end = (
            datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC) + timedelta(days=1)
            if day
            else datetime(2100, 1, 1, tzinfo=UTC)
        )
    except ValueError as exc:
        typer.echo("ERRO: data no formato AAAA-MM-DD.")
        raise typer.Exit(code=1) from exc
    # all stored history up to the day (daily bars are small); without --date, the last day
    source = HistoricalBarSource(insts, BarInterval.D1, datetime(2010, 1, 1, tzinfo=UTC), end)
    try:
        engine = FeatureEngine()
        history = attach_external([engine.on_bar(bar) for bar in source.events()])
    except MissingDataError as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    return pairs, insts, history


def _feature_text(name: str, v: float | None) -> str:
    if v is None:
        return "n/d"
    if name.startswith("ret_"):
        v = math.exp(v) - 1  # shown as the plain price change; stored as log return
    kind = FEATURE_LABELS[name][1]
    return pt(v * 100, 1) + "%" if kind == "pct" else pt(v, 0 if kind == "int" else 2)


@research_app.command("features")
def research_features(
    day: str = typer.Option("", "--date", help="Data AAAA-MM-DD (padrão: o último dia guardado)"),
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", help="Pares separados por vírgula"),
) -> None:
    """Indicadores de cada ativo num dia (velas diárias), só com dados até aquele dia."""
    pairs, insts, history = _feature_history(day, symbols)
    last = {r.instrument: r for r in history}
    rows = [last[i] for i in insts if i in last]
    typer.echo(
        "Indicadores no fechamento de "
        + ", ".join(f"{r.instrument.split(':')[1]} {r.open_time:%Y-%m-%d}" for r in rows)
        + " (calculados só com dados até esse dia)"
    )
    typer.echo(f"{'':<62}" + "".join(f"{p:>12}" for p in pairs))
    for name in FEATURES:
        label = FEATURE_LABELS[name][0]
        cells = [_feature_text(name, r.values[name]) for r in rows]
        typer.echo(f"{label:<62}" + "".join(f"{c:>12}" for c in cells))
    typer.echo(
        "n/d = histórico insuficiente para esse indicador (ex.: 200 dias para a média de 200)."
    )
    typer.echo(
        "Variação = mudança do preço no período. As três volatilidades diferem porque as de"
        " máx./mín. contam também a oscilação dentro do dia: dias agitados que fecham perto de"
        " onde abriram aumentam essas e não a de fechamentos."
    )


DIMENSION_LABELS: dict[str, str] = {
    "trend": "Tendência (+ = alta, - = baixa)",
    "volatility": "Volatilidade (+ = agitado, - = calmo)",
    "buy_pressure": "Pressão compradora (+ = mais compras)",
    "sentiment": "Humor (Medo e Ganância; + = ganância)",
    "liquidity": "Stablecoins (dinheiro novo em 30 dias; + = entrando)",
    "valuation": "MVRV (preço x o que os donos pagaram; + = caro)",
    "exchange_flows": "Fluxo às corretoras (+ = mais moedas entrando)",
}


def _score_cell(d: DimensionScore | None) -> str:
    return "n/d" if d is None else f"{d.score:+.0f}, conf. {d.confidence_label}"


@research_app.command("scores")
def research_scores(
    day: str = typer.Option("", "--date", help="Data AAAA-MM-DD (padrão: o último dia guardado)"),
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", help="Pares separados por vírgula"),
    days: int = typer.Option(
        0, "--historico", min=0, help="Mostrar também as notas dos N dias anteriores"
    ),
) -> None:
    """Notas de -100 a +100 por dimensão num dia, comparando só com o passado de cada ativo."""
    pairs, insts, history = _feature_history(day, symbols)
    params = ScoreParams()
    scored = score_rows(history, params)
    last = {r.instrument: r for r in scored}
    rows = [last[i] for i in insts if i in last]
    if not rows:
        typer.echo("ERRO: nenhum dado para esses pares.")
        raise typer.Exit(code=1)
    typer.echo(
        "Notas por dimensão no fechamento de "
        + ", ".join(f"{r.instrument.split(':')[1]} {r.open_time:%Y-%m-%d}" for r in rows)
    )
    typer.echo(
        f"Cada nota compara o valor do dia com os dias anteriores do mesmo ativo (até"
        f" {params.window // 365} anos para trás), sem olhar o futuro: -100 = o menor já visto"
        " nessa janela, 0 = normal, +100 = o maior."
    )
    typer.echo("")
    typer.echo(f"{'':<54}" + "".join(f"{p:>20}" for p in pairs))
    for name, label in DIMENSION_LABELS.items():
        typer.echo(f"{label:<54}" + "".join(f"{_score_cell(r.dimensions[name]):>20}" for r in rows))
    raw = {r.instrument: r.values for r in history}
    for r in rows:
        typer.echo("")
        pair = r.instrument.split(":")[1]
        if all(d is None for d in r.dimensions.values()):
            mine = [h for h in history if h.instrument == r.instrument]
            typer.echo(
                f"{pair}: sem notas neste dia. Há {len(mine)} dias guardados até ele, desde"
                f" {mine[0].open_time:%Y-%m-%d}. Cada indicador precisa de"
                f" {params.min_history} valores anteriores, e alguns só existem após 200 dias"
                " de velas: para ter nota, guarde velas diárias de uns 2 anos antes da data."
            )
            continue
        typer.echo(f"Principais fatores, {pair} (valor do indicador → nota):")
        for name, label in DIMENSION_LABELS.items():
            d = r.dimensions[name]
            if d is None:
                continue
            typer.echo(f"  {label.split(' (')[0]} {d.score:+.0f}:")
            for feat, v in d.contributors[:3]:
                share = (v + 100) / 2
                digits = 0 if 10 <= share <= 90 else 1
                typer.echo(
                    f"    {FEATURE_LABELS[feat][0]}: {_feature_text(feat, raw[r.instrument][feat])}"
                    f" → {v:+.0f} (acima de {pt(share, digits)}% dos dias anteriores)"
                )
    if days:
        for inst, pair in zip(insts, pairs, strict=True):
            mine = [r for r in scored if r.instrument == inst][-days - 1 :]
            typer.echo("")
            typer.echo(f"Notas dos últimos dias, {pair}:")
            typer.echo(
                f"{'Dia':<12}"
                + "".join(f"{lbl.split(' (')[0]:>22}" for lbl in DIMENSION_LABELS.values())
            )
            for r in mine:
                typer.echo(
                    f"{r.open_time:%Y-%m-%d}  "
                    + "".join(f"{_score_cell(r.dimensions[n]):>22}" for n in DIMENSION_LABELS)
                )
    typer.echo("")
    typer.echo(
        "n/d = histórico insuficiente (a nota exige 1 ano de valores anteriores do indicador)."
    )
    typer.echo(
        "conf. = confiança na nota (regra prática, não validada): alta quando os indicadores"
        " da dimensão apontam para o mesmo lado, todos existem e há bastante histórico para"
        " comparar (cai aos poucos com menos de 4 anos). Com um indicador só (pressão"
        " compradora), no máximo média. Nota relativa: num topo depois de altas ainda maiores,"
        " a tendência pode sair só moderada."
    )
    typer.echo(
        "A nota diz se o valor está alto ou baixo para o próprio ativo, não em absoluto: compras"
        " a mercado de 51% do volume são quase neutras, mas podem ganhar nota alta se esse"
        " ativo costuma ficar em 49%."
    )


def _snapshot_days(start: datetime, stop: datetime) -> list[datetime]:
    return [start + timedelta(days=k) for k in range((stop - start).days + 1)]


REGIME_LABELS: dict[str, str] = {
    "bull_calm": "Alta calma",
    "bull_volatile": "Alta agitada",
    "range": "Lateral",
    "bear": "Baixa",
    "capitulation": "Capitulação",
    "euphoria": "Euforia",
}


def _forward_30d(feats: list[FeatureRow]) -> list[float | None]:
    """Price change over the next 30 days (for the history table only, never for decisions)."""
    out: list[float | None] = []
    for i in range(len(feats)):
        later = feats[i + 30].values["ret_30d"] if i + 30 < len(feats) else None
        out.append(None if later is None else math.exp(later) - 1)
    return out


def _after_text(after: list[float], cases: int, few: int) -> str:
    if not after:
        return "-"
    text = pt(100 * sum(after) / len(after), 1) + "%"
    return text + (" (poucos casos)" if cases < few else "")


def _print_regimes(pair: str, regs: list[RegimeRow], fwd: list[float | None]) -> None:
    labelled = [i for i, r in enumerate(regs) if r.regime is not None]
    typer.echo("")
    if not labelled:
        typer.echo(f"{pair}: sem regimes ainda (as notas exigem 1 ano de histórico).")
        return
    first, last = regs[labelled[0]], regs[-1]
    now = REGIME_LABELS[last.regime] if last.regime else "n/d"
    since = (
        "confirmado hoje (3 dias seguidos)"
        if last.days_in_regime == 1
        else f"há {last.days_in_regime} dias desde a confirmação"
    )
    typer.echo(
        f"{pair}: regime em {last.open_time:%Y-%m-%d}: {now}, {since}"
        + (
            f" (hoje, sozinho, o dia seria: {REGIME_LABELS[last.raw]})"
            if last.raw and last.raw != last.regime
            else ""
        )
    )
    seq = [r.regime for r in regs]
    runs = spells(seq)
    daily = transition_matrix(seq)
    typer.echo(f"Histórico de {first.open_time:%Y-%m-%d} a {last.open_time:%Y-%m-%d}:")
    typer.echo(
        f"  {'Regime':<14}{'Dias':>6}{'% tempo':>9}{'Vezes':>7}{'Dura (média)':>14}"
        f"{'Fica amanhã':>13}{'Preço 30d depois (média)':>27}"
    )
    few = 5
    total = len(labelled)
    for code, label in REGIME_LABELS.items():
        idx = [i for i in labelled if seq[i] == code]
        mine = [n for c, _, n in runs if c == code]
        after = [x for i in idx if (x := fwd[i]) is not None]
        stay = daily[code][code]
        typer.echo(
            f"  {label:<14}{len(idx):>6}{pt(100 * len(idx) / total, 0) + '%':>9}{len(mine):>7}"
            + f"{(pt(sum(mine) / len(mine), 0) + ' dias') if mine else '-':>14}"
            + f"{(pt(100 * stay, 0) + '%') if mine else '-':>13}"
            + f"{_after_text(after, len(mine), few):>27}"
        )
    every = [x for i in labelled if (x := fwd[i]) is not None]
    typer.echo(
        f"  {'Todos os dias':<14}{total:>6}{'100%':>9}{'':>7}{'':>14}{'':>13}"
        f"{_after_text(every, few, few):>27}"
    )
    moves: dict[str, dict[str, int]] = {}
    for (a, _, _), (b, _, _) in itertools.pairwise(runs):
        moves.setdefault(a, {}).setdefault(b, 0)
        moves[a][b] += 1
    typer.echo("  Quando o regime muda, para onde vai (vezes):")
    for a, dest in moves.items():
        parts = ", ".join(
            f"{REGIME_LABELS[b]} {n}" for b, n in sorted(dest.items(), key=lambda x: -x[1])
        )
        typer.echo(f"    {REGIME_LABELS[a]} → {parts}")
    typer.echo("  Últimas mudanças:")
    for (a, _, _), (b, start, _) in list(itertools.pairwise(runs))[-6:]:
        typer.echo(f"    {regs[start].open_time:%Y-%m-%d}: {REGIME_LABELS[a]} → {REGIME_LABELS[b]}")


@research_app.command("regimes")
def research_regimes(
    day: str = typer.Option("", "--date", help="Último dia AAAA-MM-DD (padrão: o último guardado)"),
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", help="Pares separados por vírgula"),
    save: bool = typer.Option(False, "--salvar", help="Gravar a tabela por data em CSV"),
) -> None:
    """Regime de mercado de cada dia (regras simples sobre as notas) e como eles se sucedem."""
    pairs, insts, history = _feature_history(day, symbols)
    scored = score_rows(history, ScoreParams())
    regs = regime_rows(scored)
    typer.echo(
        "Regimes por regras simples sobre as notas (limites escolhidos à mão, não validados)."
        " Um regime novo só vale depois de 3 dias seguidos, para um dia isolado não trocar o"
        " rótulo."
    )
    for inst, pair in zip(insts, pairs, strict=True):
        idx = [i for i, r in enumerate(regs) if r.instrument == inst]
        mine = [regs[i] for i in idx]
        feats = [history[i] for i in idx]
        _print_regimes(pair, mine, _forward_30d(feats))
        if save and mine:
            keep = [(r, scored[i]) for r, i in zip(mine, idx, strict=True) if r.regime]

            def note(sr: ScoreRow, dim: str) -> float | None:
                d = sr.dimensions[dim]
                return None if d is None else round(d.score, 1)

            frame = pl.DataFrame(
                {
                    "data": [f"{r.open_time:%Y-%m-%d}" for r, _ in keep],
                    "regime": [REGIME_LABELS[r.regime or ""] for r, _ in keep],
                    "regime_do_dia_sem_confirmacao": [
                        REGIME_LABELS[r.raw] if r.raw else "" for r, _ in keep
                    ],
                    "dias_desde_confirmacao": [r.days_in_regime for r, _ in keep],
                    "nota_tendencia": [note(sr, "trend") for _, sr in keep],
                    "nota_volatilidade": [note(sr, "volatility") for _, sr in keep],
                    "nota_pressao_compradora": [note(sr, "buy_pressure") for _, sr in keep],
                }
            )
            out = data_dir() / "research" / "regimes" / f"{pair}_1d.csv"
            atomic_write(
                out,
                lambda tmp, f=frame: f.write_csv(
                    tmp, separator=";", decimal_comma=True, include_bom=True
                ),
            )
            typer.echo(
                f"  Tabela por data salva em {out} (separada por ponto e vírgula, abre no"
                " Excel; começa no primeiro dia com regime)"
            )
    typer.echo("")
    typer.echo(
        "Fica amanhã = chance de o regime continuar no dia seguinte. Preço 30d depois ="
        " variação média do preço nos 30 dias após os dias daquele regime: descreve o"
        " passado, não é previsão. Compare com a linha Todos os dias: num período em que o"
        " preço subiu muito, quase todo regime tem média positiva."
    )
    typer.echo(
        "Os números usam só o histórico até a data escolhida, por isso mudam com --date."
        " Capitulação quase sempre vira Baixa porque, depois da queda violenta, a tendência"
        " continua negativa; a recuperação, quando vem, aparece depois como Lateral."
    )


@research_app.command("snapshot")
def research_snapshot(
    day: str = typer.Option("", "--date", help="Data AAAA-MM-DD (padrão: o último dia guardado)"),
    until: str = typer.Option("", "--ate", help="Última data de um intervalo (com --salvar)"),
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", help="Pares separados por vírgula"),
    save: bool = typer.Option(False, "--salvar", help="Gravar em data/intelligence/snapshots"),
) -> None:
    """Retrato do mercado num dia: notas por ativo e do mercado, reconstruível byte a byte."""
    if until and not (day and save):
        typer.echo(
            "ERRO: --ate grava um intervalo de dias e precisa de --date (primeiro dia) e"
            " --salvar. Na tela cabe um dia por vez: use só --date."
        )
        raise typer.Exit(code=1)
    _, _, history = _feature_history(until or day, symbols)
    params = ScoreParams()
    scored = score_rows(history, params)
    rows = with_chain(history, scored, regime_rows(scored))
    closes: dict[str, datetime] = {}
    for f in history:  # as_of of a day = when its last daily candle became available
        key = f"{f.open_time:%Y-%m-%d}"
        closes[key] = max(closes.get(key, f.available_time), f.available_time)
    if not closes:
        typer.echo("ERRO: nenhum dado para esses pares.")
        raise typer.Exit(code=1)
    first = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC) if day else None
    last = datetime.strptime(max(closes), "%Y-%m-%d").replace(tzinfo=UTC)
    days = _snapshot_days(first, last) if (first and until) else [first or last]
    wanted = [d for d in days if f"{d:%Y-%m-%d}" in closes]
    if not wanted:
        typer.echo("ERRO: nenhuma vela diária guardada nessa data.")
        raise typer.Exit(code=1)
    snaps = [
        build_snapshot(rows, closes[k], "1d", 86_400, params, k)
        for k in (f"{d:%Y-%m-%d}" for d in wanted)
    ]
    if len(snaps) == 1:
        _print_snapshot(snaps[0])
    if save:
        root = data_dir()
        created = same = 0
        for snap in snaps:
            try:
                _, new_file = save_snapshot(snap, root)
            except SnapshotMismatchError as exc:
                typer.echo(
                    f"ATENÇÃO: o retrato salvo de {snap.day} é DIFERENTE do"
                    f" reconstruído agora; não sobrescrevi ({exc})."
                    " Isso acontece se os dados ou o método mudaram."
                )
                raise typer.Exit(code=1) from exc
            created += new_file
            same += not new_file
        typer.echo(
            f"Salvos {created} retrato(s) novo(s); {same} já existiam e são idênticos byte a"
            f" byte ao reconstruído agora. Pasta: {snapshot_path(root, '1d', 'x').parent}"
        )


def _print_snapshot(snap: MarketStateSnapshot) -> None:
    data = snap.payload
    typer.echo(
        f"Retrato do mercado do dia {snap.day} (velas diárias), com o que se sabia em"
        f" {snap.as_of:%Y-%m-%d %H:%M} UTC"
    )
    names = [a["instrument"].split(":")[1] for a in data["assets"]]
    typer.echo(f"{'':<40}" + "".join(f"{n:>20}" for n in [*names, "Mercado"]))
    for name, label in DIMENSION_LABELS.items():
        cells = [a["dimensions"][name] for a in data["assets"]] + [data["market"][name]]
        typer.echo(
            f"{label:<40}"
            + "".join(
                f"{'n/d' if c is None else f'{c["score"]:+.0f}, conf. {c["confidence_label"]}':>20}"
                for c in cells
            )
        )
    stale = [n for n, a in zip(names, data["assets"], strict=True) if a["stale"]]
    if stale:
        typer.echo(f"Sem vela nesse dia (fora do Mercado): {', '.join(stale)}")
    typer.echo("Mercado = média simples dos ativos (regra prática, não validada).")
    typer.echo("")
    for a in data["assets"]:
        typer.echo(a["text"].replace("**", ""))
        typer.echo("")
    typer.echo(data["text"])
    typer.echo("")
    typer.echo(f"Impressão digital do retrato (SHA-256): {snap.sha256}")
    typer.echo(
        f"Método {data['method_hash']} · dados {data['inputs_hash'][:16]} ·"
        f" formato v{data['schema_version']}"
    )
    typer.echo(
        "Esses códigos mudam se o método de cálculo ou os dados guardados mudarem; aí o"
        ' retrato também muda. No arquivo, retornos ficam em log (veja "units").'
    )


@app.command("ui")
def ui(port: int = typer.Option(8501, help="Porta local do painel")) -> None:
    """Abre o painel no navegador, só neste computador (127.0.0.1), com senha."""
    from crypto_intel.interfaces.dashboard_data import PASSWORD_ENV  # noqa: PLC0415

    if not os.environ.get(PASSWORD_ENV):
        typer.echo(
            f"ERRO: defina uma senha na variável {PASSWORD_ENV} antes (veja o guia)."
            " Sem senha o painel não abre."
        )
        raise typer.Exit(code=1)
    script = Path(__file__).with_name("dashboard.py")
    typer.echo(f"Painel em http://127.0.0.1:{port} (Ctrl+C para fechar).")
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(script),
        "--server.address",
        "127.0.0.1",
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
        "--client.toolbarMode",
        "minimal",
    ]
    raise typer.Exit(code=subprocess.call(cmd))  # noqa: S603 - fixed command, no user text


@report_app.command("daily")
def report_daily(
    download: bool = typer.Option(
        True, "--baixar/--sem-baixar", help="Baixar as velas novas antes (padrão: sim)"
    ),
) -> None:
    """Gera agora o relatório diário (o agendador faz isso sozinho às 08:00). Com --baixar,
    atualiza antes as velas e os dados de fora do preço."""
    from crypto_intel.interfaces.scheduler import daily_job, refresh_external  # noqa: PLC0415

    configure_logging("WARNING")
    clock = SystemClock()
    store = _job_store(retry_later=False)
    try:
        path = run_recorded(
            store,
            clock,
            "daily_report_manual",
            lambda: daily_job(
                clock, BinanceVisionClient(), download=download, refresh=refresh_external
            ),
        )
    except MissingDataError as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    typer.echo(path.read_text(encoding="utf-8"))
    typer.echo(f"Relatório salvo em {path}")


@report_app.command("semanal")
def report_weekly() -> None:
    """Gera agora o relatório semanal (o agendador faz isso sozinho às segundas, 08:15)."""
    from crypto_intel.interfaces.weekly_report import (  # noqa: PLC0415
        build_weekly_report,
        save_weekly_report,
    )

    report = build_weekly_report(data_dir(), SystemClock().now(), STATUS_JSON)
    path = save_weekly_report(report, data_dir())
    typer.echo(report.text)
    typer.echo(f"\nRelatório salvo em {path}")


def _job_store(retry_later: bool = True) -> PostgresJobRuns | None:
    """The job log, or None with a message saying why runs will not be recorded.

    A long-running scheduler keeps the store when the database is down (it may come back);
    a one-off command drops it.
    """
    try:
        store = PostgresJobRuns(conninfo())
    except DatabaseNotConfiguredError:
        typer.echo("Aviso: banco não configurado (.env); as execuções não serão registradas.")
        return None
    try:
        store.recent(1)
    except psycopg.Error:
        typer.echo(
            "Aviso: banco desligado; as execuções não serão registradas"
            f"{' até ele voltar' if retry_later else ''}. Para ligar: docker compose up -d postgres"
        )
        return store if retry_later else None
    return store


@app.command("jobs")
def jobs(limit: int = typer.Option(10, "--ultimas", help="Quantas execuções mostrar")) -> None:
    """Últimas execuções das rotinas automáticas, gravadas no banco (job_runs)."""
    try:
        runs = PostgresJobRuns(conninfo()).recent(limit)
    except DatabaseNotConfiguredError as exc:
        typer.echo(f"ERRO: {exc}. Copie .env.example para .env.")
        raise typer.Exit(code=1) from exc
    except psycopg.Error as exc:
        typer.echo("ERRO: banco desligado. Rode: docker compose up -d postgres")
        raise typer.Exit(code=1) from exc
    if not runs:
        typer.echo("Nenhuma execução registrada ainda. Rode `ci scheduler` e espere as 08:00.")
        return
    names = {"ok": "ok", "failed": "FALHOU", "running": "rodando (ou interrompida)"}
    typer.echo("Últimas execuções (horário de Brasília):")
    for r in runs:
        start = r.started_at.astimezone(DISPLAY_TZ)
        took = (
            f"{(r.finished_at - r.started_at).total_seconds():.0f} s".replace(".", ",")
            if r.finished_at
            else "-"
        )
        line = f"  {start:%d/%m/%Y %H:%M}  {r.job_id}  {names.get(r.status, r.status)}  {took}"
        typer.echo(f"{line}  {r.detail}" if r.detail else line)


@app.command("scheduler")
def scheduler() -> None:
    """Deixa rodando: todo dia às 08:00 (Brasília) atualiza os dados e gera o relatório."""
    from crypto_intel.interfaces.scheduler import (  # noqa: PLC0415
        build_scheduler,
        missed_today,
        next_report_time,
    )

    configure_logging()
    clock = SystemClock()
    store = _job_store()
    if missed_today(clock.now()):
        typer.echo("O relatório de hoje ainda não saiu (PC desligado às 08:00?): gerando agora.")
    sched = build_scheduler(clock, store=store)
    nxt = next_report_time(clock.now())
    typer.echo(
        f"Agendador ligado. Próximo relatório: {nxt:%d/%m/%Y %H:%M} (Brasília)."
        " Deixe este terminal aberto; Ctrl+C para parar."
    )
    try:
        sched.start()  # blocks until Ctrl+C
    except (KeyboardInterrupt, SystemExit):
        typer.echo("Agendador parado.")


@testnet_app.command("check")
def testnet_check() -> None:
    """Confere a chave da testnet: lê o saldo da conta de teste (não envia ordens)."""
    try:
        credentials = load_credentials()
    except BinanceTestnetNotConfiguredError as exc:
        typer.echo(f"Chave da testnet não configurada ({exc}).")
        typer.echo("Coloque BINANCE_TESTNET_API_KEY e BINANCE_TESTNET_API_SECRET no arquivo .env.")
        raise typer.Exit(code=1) from exc
    typer.echo(f"Chave encontrada: {credentials.masked_key} (o segredo nunca é mostrado)")
    try:
        account = BinanceTestnetClient(credentials, SystemClock()).account()
    except httpx.HTTPStatusError as exc:
        typer.echo(f"A testnet recusou a chave: {exc}")
        typer.echo(
            "Confira se copiou a chave e o segredo inteiros, sem espaços,"
            " e se a chave é do tipo HMAC criada em testnet.binance.vision."
        )
        raise typer.Exit(code=1) from exc
    except httpx.TransportError as exc:
        typer.echo(f"Sem conexão com a testnet: {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo("Conexão com a testnet: ok (dinheiro de mentira, nada é real)")
    typer.echo(f"Tipo de conta: {account.get('accountType', '?')}")
    typer.echo(f"Pode negociar: {'sim' if account.get('canTrade') else 'não'}")
    balances = cast(list[dict[str, str]], account.get("balances", []))
    shown = [b for b in balances if b.get("asset") in {"USDT", "BTC", "ETH", "BNB"}]
    typer.echo(f"Moedas com saldo: {len(balances)}. Principais:")
    for b in shown:
        free = float(Decimal(b.get("free", "0")))
        typer.echo(f"  {b['asset']}: {pt(free, 8 if b['asset'] != 'USDT' else 2)} livre")
    typer.echo("Saque: o robô não tem nenhuma função de saque, e a testnet não permite saques.")


@testnet_app.command("relogio")
def testnet_clock() -> None:
    """Compara o relógio do PC com o da Binance (só mostra; não aciona nada)."""
    try:
        credentials = load_credentials()
    except BinanceTestnetNotConfiguredError as exc:
        typer.echo(f"Chave da testnet não configurada ({exc}).")
        raise typer.Exit(code=1) from exc
    clock = SystemClock()
    try:
        exchange = BinanceTestnetClient(credentials, clock).server_time()
    except (httpx.HTTPStatusError, httpx.TransportError) as exc:
        typer.echo(f"Não consegui ler o relógio da testnet: {exc}")
        raise typer.Exit(code=1) from exc
    drift_ms = abs((clock.now() - exchange).total_seconds()) * 1000
    limit = load_config(DEFAULT_CONFIG).kill_switch_automatico.relogio_desvio_maximo_ms
    typer.echo(f"Diferença entre o relógio do PC e o da Binance: {pt(drift_ms, 0)} ms")
    typer.echo(f"Limite do botão de emergência automático: {pt(limit, 0)} ms")
    if drift_ms <= limit:
        typer.echo("Resultado: ok, o relógio está certo.")
    else:
        typer.echo(
            "Resultado: FORA do limite. Com o robô ligado, isto bloquearia ordens novas."
            " Acerte o relógio do Windows (Configurações > Hora e idioma > Sincronizar agora)."
        )
        raise typer.Exit(code=2)


def _telegram_bot() -> TelegramBot:
    try:
        return telegram.bot_from_env()
    except telegram.TelegramNotConfiguredError as exc:
        typer.echo(f"Bot do Telegram não configurado ({exc}).")
        raise typer.Exit(code=1) from exc


@telegram_app.command("setup")
def telegram_setup(
    chat_id: int = typer.Option(0, "--chat-id", help="Use este chat (quando houver mais de um)"),
) -> None:
    """Descobre o seu chat com o bot e guarda TELEGRAM_CHAT_ID no .env."""
    bot = _telegram_bot()
    if not chat_id:
        try:
            chats = [c for c in bot.recent_chats() if c.kind == "private"]
        except telegram.TelegramError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1) from exc
        if not chats:
            typer.echo(
                "Nenhuma mensagem recente para o bot. Abra o seu bot no Telegram,"
                ' mande um "oi" e rode este comando de novo.'
            )
            raise typer.Exit(code=1)
        if len(chats) > 1:
            typer.echo("Mais de uma pessoa escreveu para o bot. Escolha com --chat-id:")
            for c in chats:
                typer.echo(f"  {c.chat_id}  {c.name}")
            raise typer.Exit(code=1)
        chat_id = chats[0].chat_id
        typer.echo(f"Chat encontrado: {chats[0].name} ({chat_id})")
    if telegram.save_chat_id(chat_id):
        typer.echo(f"TELEGRAM_CHAT_ID={chat_id} guardado no .env")
    else:
        typer.echo("O .env já tem TELEGRAM_CHAT_ID; não mudei nada.")


@telegram_app.command("test")
def telegram_test() -> None:
    """Manda uma mensagem de teste para o seu Telegram."""
    try:
        telegram.send_alert(
            "✅ Teste do robô crypto-intel: os alertas do Telegram estão funcionando."
            " Nenhuma ordem foi enviada."
        )
    except (telegram.TelegramNotConfiguredError, telegram.TelegramError) as exc:
        typer.echo(f"Não consegui mandar: {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo("Mensagem de teste enviada. Confira no seu Telegram.")


def _order_journal() -> PostgresOrderJournal | None:
    """The order journal in Postgres, or None when the database is not configured.
    Configured but unreachable: stop here, before any order (fail closed)."""
    try:
        journal = PostgresOrderJournal(conninfo())
    except DatabaseNotConfiguredError:
        typer.echo("Banco de dados não configurado: ordens registradas só no arquivo.")
        return None
    try:
        journal.check()
    except psycopg.Error as exc:
        typer.echo(
            f"Banco de dados fora do ar ({type(exc).__name__}); nenhuma ordem foi enviada."
            " Abra o Docker Desktop e rode: docker compose up -d postgres"
        )
        raise typer.Exit(code=1) from exc
    typer.echo("Registro de ordens: banco de dados (tabelas orders e order_events).")
    return journal


@testnet_app.command("ordens")
def testnet_orders(
    limite: int = typer.Option(20, "--limite", min=1, max=500, help="Quantos eventos mostrar"),
) -> None:
    """Mostra os últimos eventos de ordens gravados no banco de dados."""
    try:
        journal = PostgresOrderJournal(conninfo())
        events = journal.events(limite)
    except DatabaseNotConfiguredError as exc:
        typer.echo(f"Banco de dados não configurado ({exc}).")
        raise typer.Exit(code=1) from exc
    except psycopg.Error as exc:
        typer.echo(f"Banco de dados fora do ar ({type(exc).__name__}).")
        raise typer.Exit(code=1) from exc
    if not events:
        typer.echo("Nenhuma ordem gravada no banco ainda.")
        return
    typer.echo("Últimos eventos de ordens (mais novo primeiro):")
    for at, coid, event, status, filled in events:
        typer.echo(f"  {at:%d/%m %H:%M:%S} UTC  {coid}  {event}  {status}  executado {filled}")


@testnet_app.command("conferir")
def testnet_reconcile() -> None:
    """Compara as ordens do robô com as da Binance de teste (só mostra; não aciona nada)."""
    from crypto_intel.execution.adapters.binance_broker import (  # noqa: PLC0415
        exchange_snapshot,
    )
    from crypto_intel.execution.oms import OrderManager  # noqa: PLC0415
    from crypto_intel.execution.reconciler import is_robot_order, reconcile  # noqa: PLC0415

    try:
        credentials = load_credentials()
    except BinanceTestnetNotConfiguredError as exc:
        typer.echo(f"Chave da testnet não configurada ({exc}).")
        raise typer.Exit(code=1) from exc
    journal = _order_journal()
    path = data_dir() / "testnet" / "orders.json"
    if journal is not None:
        oms = journal.load()
    else:
        oms = OrderManager.load(path) if path.is_file() else OrderManager()
    instruments = {o.intent.instrument for o in oms.orders.values()} | {"BINANCE:BTCUSDT"}
    try:
        snapshot = exchange_snapshot(BinanceTestnetClient(credentials, SystemClock()), instruments)
    except (httpx.HTTPStatusError, httpx.TransportError) as exc:
        typer.echo(f"Não consegui consultar a testnet: {exc}")
        raise typer.Exit(code=1) from exc
    mine = [o for o in snapshot.open_orders if is_robot_order(o.client_order_id)]
    typer.echo(f"Ordens no registro do robô: {len(oms.orders)} ({len(oms.open_orders())} abertas)")
    typer.echo(f"Ordens abertas na corretora: {len(snapshot.open_orders)} ({len(mine)} do robô)")
    diffs = reconcile(oms, {}, snapshot)
    if not diffs:
        typer.echo("Resultado: tudo bate.")
        return
    typer.echo("Resultado: NÃO bate. Com o robô ligado, isto acionaria o botão de emergência:")
    for d in diffs:
        typer.echo(f"  - {d}")
    raise typer.Exit(code=2)


@testnet_app.command("ordem-teste")
def testnet_order_test(
    valor: float = typer.Option(
        20, "--valor", min=5, max=100, help="Valor da compra em USDT de teste"
    ),
) -> None:
    """Compra e vende um pouco de BTC na testnet, passando pelo risco e pelo botão de emergência."""
    from crypto_intel.interfaces.kill_cli import state_dir  # noqa: PLC0415
    from crypto_intel.interfaces.testnet_demo import TestnetDemo  # noqa: PLC0415
    from crypto_intel.risk.engine import RiskEngine, RiskLimits  # noqa: PLC0415
    from crypto_intel.risk.kill_switch import KillSwitch  # noqa: PLC0415

    _setup("testnet_order_test", "BTCUSDT")
    try:
        credentials = load_credentials()
    except BinanceTestnetNotConfiguredError as exc:
        typer.echo(f"Chave da testnet não configurada ({exc}). Rode antes: ci testnet check")
        raise typer.Exit(code=1) from exc
    journal = _order_journal()  # before anything else: no database, no order
    clock = SystemClock()
    engine = RiskEngine(
        RiskLimits.from_project(load_config(DEFAULT_CONFIG)),
        CostModel(load_fee_schedule(DEFAULT_FEES)),
        strict=True,
    )
    demo = TestnetDemo(
        BinanceTestnetClient(credentials, clock),
        BinanceMarketClient(base_url="https://testnet.binance.vision"),
        KillSwitch(state_dir(), clock),
        engine,
        clock,
        data_dir() / "testnet" / "orders.json",
        journal=journal,
    )
    typer.echo("Testnet: dinheiro de mentira. Nenhuma ordem vai para a Binance de verdade.")
    try:
        report = demo.run(Decimal(str(valor)))
    except Exception as exc:
        typer.echo(f"PARADO: {exc}")
        raise typer.Exit(code=1) from exc
    for i, step in enumerate(report.steps, 1):
        typer.echo(f"{i}. {'ok ' if step.ok else 'NÃO'} {step.title}: {step.detail}")
    if report.fees:
        fees = ", ".join(f"{v} {k}" for k, v in report.fees.items())
        typer.echo(f"Taxas pagas (de mentira): {fees}")
    typer.echo(f"Registro das ordens: {data_dir() / 'testnet' / 'orders.json'}")
    summary = "concluído" if report.ok else "parou antes do fim"
    typer.echo(f"Resultado: {summary}.")
    try:
        telegram.send_alert(
            f"Testnet (dinheiro de mentira): teste de ordens {summary}."
            f" Comprado {report.bought} BTC, vendido {report.sold} BTC."
        )
    except (telegram.TelegramNotConfiguredError, telegram.TelegramError) as exc:
        typer.echo(f"(Aviso no Telegram não enviado: {exc})")
    if not report.ok:
        raise typer.Exit(code=1)


PEG_LOG = "usdt_peg.jsonl"


@monitor_app.command("usdt")
def monitor_usdt() -> None:
    """Quanto o USDT está longe de 1 dólar (duas fontes; só leitura, sem ordens)."""
    _setup("monitor_usdt", "USDT")
    clock = SystemClock()
    limit = load_config(DEFAULT_CONFIG).risco.depeg_maximo_stablecoin
    prices: dict[str, tuple[Decimal, datetime]] = {}
    mid: Decimal | None = None
    problems: list[str] = []
    try:
        prices = llama_prices(
            json.loads(DefiLlamaClient().current_prices_raw(["tether", "usd-coin"]))
        )
    except (httpx.HTTPError, ValueError) as exc:
        problems.append(f"DefiLlama sem resposta válida ({exc})")
    try:
        mid = book_mid(json.loads(BinanceMarketClient().book_ticker_raw("USDCUSDT")))
    except BinanceBannedError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        problems.append(f"Binance sem resposta válida ({exc})")
    kraken: Decimal | None = None
    try:
        kraken = kraken_mid(json.loads(KrakenClient().ticker_raw("USDTUSD")))
    except (httpx.HTTPError, ValueError) as exc:
        problems.append(f"Kraken sem resposta válida ({exc})")
    now = clock.now()
    report = assess_peg(quotes_from(prices, mid, now, kraken), now, limit)
    typer.echo(f"USDT em dólar, {now:%Y-%m-%d %H:%M} UTC (limite: {pt(float(limit * 100), 1)}%)")
    for q in report.stale:
        problems.append(f"{q.source}: cotação velha ({q.as_of:%Y-%m-%d %H:%M} UTC), ignorada")
    fresh = len(report.quotes) - len(report.stale)
    for q in report.quotes:
        old = " (velho, ignorado)" if q in report.stale else ""
        typer.echo(f"  {q.source}: US$ {q.usd:.4f}{old}")
    for p in problems:
        typer.echo(f"  AVISO: {p}")
    if report.deviation is not None:
        typer.echo(f"Maior distância de 1 dólar: {pt(float(report.deviation * 100), 2)}%")
    typer.echo(f"Situação: {report.level.value}")
    if report.level is PegLevel.WATCH:
        typer.echo("Passou da metade do limite: acompanhar de perto.")
    if report.blocks_new_risk:
        typer.echo(
            "Pelas regras de risco, nenhuma compra nova deve ser feita enquanto isso durar"
            " (sem dado conta como problema)."
        )
    log = data_dir() / "monitor" / PEG_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "checked_at": now.isoformat(),
                    "level": report.level.name,
                    "deviation": None if report.deviation is None else str(report.deviation),
                    "quotes": [
                        {"source": q.source, "usd": str(q.usd), "as_of": q.as_of.isoformat()}
                        for q in report.quotes
                    ],
                    "problems": problems,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    typer.echo(f"Registro: {log}")
    typer.echo(
        "Fontes: DefiLlama (coins.llama.fi), dados abertos; Binance (USDCUSDT);"
        " Kraken (USDTUSD, uso pessoal)"
    )
    if report.blocks_new_risk:
        raise typer.Exit(code=2)
    if fresh < 2:  # at least two of the three estimates must agree to trust "ok"
        typer.echo("Só uma estimativa valeu: resultado menos confiável (código de saída 1).")
        raise typer.Exit(code=1)


def _fmt_pct(x: float) -> str:
    return "-" if math.isnan(x) else f"{pt(x * 100, 2)}%"


def _fmt(x: float, digits: int = 2) -> str:
    return "-" if math.isnan(x) else pt(x, digits)


@research_app.command("fator")
def research_factor(
    name: str = typer.Option(..., "--fator", help=f"Fator: {', '.join(FACTORS)}"),
    symbol: str = typer.Option("BTCUSDT", help="Par cujo retorno futuro é medido"),
    start: str = typer.Option("2021-03", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    horizons: str = typer.Option("1,7,30", "--horizontes", help="Dias à frente, por vírgula"),
) -> None:
    """Quanto um dado diário antecipa o retorno futuro (IC, quintis). Conta como tentativa."""
    t0, t1 = _period(start, end)
    hs = sorted({int(h) for h in horizons.split(",") if h.strip()})
    if not hs or hs[0] < 1:
        raise typer.BadParameter("horizontes devem ser dias inteiros a partir de 1")
    symbol = symbol.strip().upper()
    try:
        points = factor_points(name, symbol)
    except FactorDataError as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    bars = load_bars(instrument_id(EXCHANGE, symbol), BarInterval.D1)
    if not bars.is_empty():
        bars = bars.filter((pl.col("open_time") >= t0) & (pl.col("open_time") < t1))
    if not points or bars.is_empty():
        typer.echo(
            f"ERRO: faltam dados do fator ou velas diárias de {symbol} no período."
            " Rode antes: ci data medo-ganancia, ci data stablecoins ou ci data blockchain."
        )
        raise typer.Exit(code=1)
    times: list[datetime] = bars["available_time"].to_list()
    closes = [float(c) for c in bars["close"].to_list()]
    values = factor_as_of(points, times, FACTOR_MAX_AGE)
    try:
        rep = analyze_factor(times, closes, values, hs)
    except ValueError as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    typer.echo(f"Fator: {name} ({FACTORS[name]}) contra o retorno futuro de {symbol}")
    typer.echo(
        f"Período com o fator: {rep.first:%Y-%m-%d} a {rep.last:%Y-%m-%d} ({rep.days} dias;"
        " cada valor só conta depois de publicado, e valor com mais de 3 dias é ignorado)"
    )
    typer.echo(
        "Giro do fator (1 - autocorrelação dos postos de um dia para o outro):"
        f" {_fmt(rep.turnover)}"
    )
    typer.echo("")
    typer.echo("IC = correlação entre o fator hoje e o retorno dos próximos dias (de -1 a 1; perto")
    typer.echo(
        "de 0 = não antecipa nada). t usa só dias sem sobreposição; |t| < 2 = pode ser acaso."
    )
    typer.echo("A faixa mostra o menor e o maior t conforme o dia em que a amostra começa.")
    typer.echo("")
    typer.echo(
        "Horizonte   Dias    IC  IC postos  Dias indep.     t   faixa do t"
        "   Q1 (fator baixo) ... Q5 (alto)   Q5-Q1"
    )
    for h in rep.horizons:
        qs = " ".join(f"{_fmt_pct(q):>7}" for q in h.quantile_means)
        typer.echo(
            f"{h.horizon:>6} d {h.n:>7} {_fmt(h.ic):>5} {_fmt(h.rank_ic):>10} {h.n_independent:>12}"
            f" {_fmt(h.t_stat):>5} {_fmt(h.t_min):>6} a {_fmt(h.t_max):<5}"
            f"   {qs}  {_fmt_pct(h.spread):>7}"
        )
    typer.echo("")
    typer.echo(
        "Atenção: olhar fatores também é uma tentativa. Este estudo fica no registro e entra"
        " na conta do teste de sorte de toda estratégia nova."
    )
    trials = 0
    for h in rep.horizons:  # each horizon looked at is one attempt
        trials = record_run(
            Entry(
                recorded_at=SystemClock().now(),
                strategy=f"fator:{name}",
                params={
                    "fator": name,
                    "par": symbol,
                    "inicio": start,
                    "fim": end,
                    "horizonte": str(h.horizon),
                },
                status="ok",
                metrics={"rank_ic": h.rank_ic, "t": h.t_stat},
            ),
            data_dir() / "research",
        )
    typer.echo(
        f"Registro de experimentos: {len(rep.horizons)} tentativas (uma por horizonte);"
        f" o fator '{name}' soma {trials}"
    )


LEADLAG_T = 3.0  # many lags are looked at: |t| of 2 happens by chance
EVENT_WARM_UP = timedelta(days=120)  # the anomaly detector needs 90 past days


@research_app.command("evento")
def research_event(
    kind: str = typer.Option(..., "--tipo", help=f"Evento: {', '.join(EVENTS)}"),
    symbol: str = typer.Option("BTCUSDT", help="Par cujo retorno depois do evento é medido"),
    start: str = typer.Option("2020-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    horizons: str = typer.Option("1,7,30", "--horizontes", help="Dias depois, por vírgula"),
) -> None:
    """O que o preço costuma fazer depois de um tipo de evento. Conta como tentativa."""
    t0, t1 = _period(start, end)
    hs = sorted({int(h) for h in horizons.split(",") if h.strip()})
    if not hs or hs[0] < 1:
        raise typer.BadParameter("horizontes devem ser dias inteiros a partir de 1")
    symbol = symbol.strip().upper()
    if kind not in EVENTS:
        typer.echo(f"ERRO: evento desconhecido '{kind}'. Disponíveis: {', '.join(EVENTS)}.")
        raise typer.Exit(code=1)
    bars = load_bars(instrument_id(EXCHANGE, symbol), BarInterval.D1)
    if not bars.is_empty():
        bars = bars.filter((pl.col("open_time") >= t0 - EVENT_WARM_UP) & (pl.col("open_time") < t1))
    first = bars.filter(pl.col("open_time") < t0).height if not bars.is_empty() else 0
    if bars.is_empty() or first >= bars.height:
        typer.echo(
            f"ERRO: sem velas diárias de {symbol} no período. Rode antes:"
            f" uv run ci data download {symbol} --interval 1d --start {start} --end {end}"
        )
        raise typer.Exit(code=1)
    days: list[datetime] = bars["open_time"].to_list()
    closes = [float(c) for c in bars["close"].to_list()]
    try:
        idx = event_indices(
            kind,
            days,
            closes,
            [float(v) for v in bars["quote_volume"].to_list()],
            bars["available_time"].to_list(),
            first,
        )
    except EventDataError as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    rep = event_study(days[first:], closes[first:], [i - first for i in idx], hs)
    typer.echo(f"Evento: {kind} ({EVENTS[kind]}) e o preço de {symbol} depois")
    typer.echo(f"Período: {rep.first:%Y-%m-%d} a {rep.last:%Y-%m-%d} ({rep.days} dias)")
    gap = max(hs)
    typer.echo(
        f"Eventos: {rep.found}; contados {len(rep.kept)} (um evento a menos de {gap} dias do"
        " anterior é ignorado, para os resultados não se repetirem)"
    )
    if rep.kept:
        typer.echo("Dias: " + ", ".join(f"{d:%d/%m/%Y}" for d in rep.kept))
    typer.echo("")
    typer.echo(
        "Cada evento começa no fechamento do dia em que ele ficou conhecido. 'Normal' é a média"
    )
    typer.echo(
        "de todas as janelas do mesmo tamanho no período. |t| < 2 = a diferença pode ser acaso."
    )
    typer.echo("Volatilidade 1,00 = o sobe e desce de um dia comum; 2,00 = o dobro.")
    typer.echo("")
    typer.echo(
        "Horizonte  Eventos  Depois  Normal  Diferença      t  Subiu depois  Subiu normal"
        "  Volatilidade"
    )
    for h in rep.horizons:
        typer.echo(
            f"{h.horizon:>6} d {h.n:>8} {_fmt_pct(h.mean):>7} {_fmt_pct(h.normal):>7}"
            f" {_fmt_pct(h.excess):>10} {_fmt(h.t_stat):>6} {_fmt_pct(h.up_share):>13}"
            f" {_fmt_pct(h.normal_up_share):>13} {_fmt(h.vol_ratio):>13}"
        )
    if any(h.n < EVENT_MIN for h in rep.horizons):
        typer.echo("")
        typer.echo(
            f"Atenção: com menos de {EVENT_MIN} eventos não dá para concluir nada; é só um"
            " retrato do que aconteceu."
        )
    typer.echo("")
    typer.echo(
        "Atenção: olhar eventos também é uma tentativa. Este estudo fica no registro e entra"
        " na conta do teste de sorte de toda estratégia nova."
    )
    trials = 0
    for h in rep.horizons:  # each horizon looked at is one attempt
        trials = record_run(
            Entry(
                recorded_at=SystemClock().now(),
                strategy=f"evento:{kind}",
                params={
                    "evento": kind,
                    "par": symbol,
                    "inicio": start,
                    "fim": end,
                    "horizonte": str(h.horizon),
                },
                status="ok",
                metrics={"excesso": h.excess, "t": h.t_stat, "eventos": float(h.n)},
            ),
            data_dir() / "research",
        )
    typer.echo(
        f"Registro de experimentos: {len(rep.horizons)} tentativas (uma por horizonte);"
        f" o evento '{kind}' soma {trials}"
    )


@research_app.command("defasagem")
def research_lead_lag(
    leader: str = typer.Option("BTCUSDT", "--lider", help="Par que viria antes"),
    follower: str = typer.Option("ETHUSDT", "--seguidor", help="Par que viria depois"),
    interval_text: str = typer.Option("1d", "--interval", help="Vela já baixada: 1d, 4h, 1h"),
    start: str = typer.Option("2020-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
    max_lag: int = typer.Option(3, "--defasagens", min=1, max=48, help="Até quantas velas"),
) -> None:
    """Se o movimento de um par vem antes do de outro (lead-lag). Conta como tentativa."""
    try:
        interval = BarInterval(interval_text)
    except ValueError as exc:
        raise typer.BadParameter(f"vela desconhecida '{interval_text}'") from exc
    t0, t1 = _period(start, end)
    leader, follower = leader.strip().upper(), follower.strip().upper()
    series: list[tuple[list[datetime], list[float]]] = []
    for sym in (leader, follower):
        bars = load_bars(instrument_id(EXCHANGE, sym), interval)
        if not bars.is_empty():
            bars = bars.filter((pl.col("open_time") >= t0) & (pl.col("open_time") < t1))
        if bars.is_empty():
            typer.echo(
                f"ERRO: sem velas {interval.value} de {sym} no período. Rode antes:"
                f" uv run ci data download {sym} --interval {interval.value}"
                f" --start {start} --end {end}"
            )
            raise typer.Exit(code=1)
        series.append((bars["open_time"].to_list(), [float(c) for c in bars["close"].to_list()]))
    try:
        rep = lead_lag(series[0], series[1], max_lag, interval.duration)
    except ValueError as exc:
        typer.echo(f"ERRO: {exc}.")
        raise typer.Exit(code=1) from exc
    unit = f"velas de {interval.value}"
    typer.echo(f"Defasagem: {leader} (líder) e {follower} (seguidor), {unit}")
    typer.echo(f"Período em comum: {rep.first:%Y-%m-%d} a {rep.last:%Y-%m-%d} ({rep.bars} velas)")
    typer.echo("")
    typer.echo("Correlação entre a variação de um par e a do outro algumas velas depois (de -1 a")
    typer.echo("1; perto de 0 = um não antecipa o outro). |t| < 2 = pode ser acaso. Defasagem 0 é")
    typer.echo("a mesma vela (só referência: não dá para operar). Positiva = o líder vem antes.")
    typer.echo("Postos = a mesma conta pela ordem dos valores (dias extremos pesam menos).")
    typer.echo("t limpo = o t de quem vem antes descontando o próprio passado de quem vem depois:")
    typer.echo("se duas moedas andam juntas e cada uma devolve parte do dia anterior, a comum")
    typer.echo("parece mostrar um líder, e o limpo não. É ele que decide.")
    typer.echo("")
    typer.echo("Defasagem  Quem vem antes      Pares  Correlação  Postos      t  t limpo")
    for r in rep.lags:
        who = "mesma vela" if r.lag == 0 else (leader if r.lag > 0 else follower)
        typer.echo(
            f"{r.lag:>9}  {who:<16} {r.n:>8} {_fmt(r.corr, 3):>11} {_fmt(r.rank_corr, 3):>7}"
            f" {_fmt(r.t_stat):>6} {_fmt(r.t_own):>8}"
        )
    tested = [r for r in rep.lags if r.lag != 0]
    strong = [r for r in tested if not math.isnan(r.t_own) and abs(r.t_own) >= LEADLAG_T]
    typer.echo("")
    typer.echo(
        f"Defasagens com |t limpo| ≥ {pt(LEADLAG_T, 1)}: {len(strong)} de {len(tested)}"
        " (com tantas olhadas, uma ou outra passa de 2 por acaso; por isso a régua é 3)"
    )
    typer.echo(
        "Atenção: olhar defasagens também é uma tentativa. Este estudo fica no registro e entra"
        " na conta do teste de sorte de toda estratégia nova."
    )
    name = f"defasagem:{leader}>{follower}:{interval.value}"
    trials = 0
    for r in tested:  # each lag looked at is one attempt
        trials = record_run(
            Entry(
                recorded_at=SystemClock().now(),
                strategy=name,
                params={"inicio": start, "fim": end, "defasagem": str(r.lag)},
                status="ok",
                metrics={"correlacao": r.corr, "t": r.t_stat, "t_limpo": r.t_own},
            ),
            data_dir() / "research",
        )
    typer.echo(
        f"Registro de experimentos: {len(tested)} tentativas (uma por defasagem); '{name}'"
        f" soma {trials}"
    )


# Known crises (SPEC 10.2 item 8), to check that the detector sees them: (name, first day)
KNOWN_CRISES = (
    ("COVID", date(2020, 3, 12)),
    ("maio de 2021", date(2021, 5, 19)),
    ("LUNA/UST", date(2022, 5, 9)),
    ("FTX", date(2022, 11, 8)),
    ("depeg do USDC", date(2023, 3, 10)),
    ("desmonte do carry trade do iene", date(2024, 8, 5)),
    ("cascata de liquidações", date(2025, 10, 10)),
)
STABLE_PAIRS = {"USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "DAIUSDT", "USDPUSDT"}


def _echo_holes(shown: pl.DataFrame, t1: datetime) -> None:
    """Warn about missing daily bars inside the period (a crisis there cannot be judged)."""
    gaps = find_gaps(shown, BarInterval.D1)
    holes: list[tuple[datetime, datetime]] = [
        (g["gap_start"], g["gap_end"] - timedelta(days=1)) for g in gaps.iter_rows(named=True)
    ]
    last: datetime = shown["open_time"].max()  # pyright: ignore[reportAssignmentType]
    if last < t1 - timedelta(days=1):
        holes.append((last + timedelta(days=1), t1 - timedelta(days=1)))
    if not holes:
        return
    missing = sum((b - a).days + 1 for a, b in holes)
    word = "buraco" if len(holes) == 1 else "buracos"
    typer.echo(f"AVISO: {missing} dias sem vela no período ({len(holes)} {word}):")
    for a, b in sorted(holes, key=lambda h: h[0] - h[1])[:5]:
        typer.echo(f"  - {a:%Y-%m-%d} a {b:%Y-%m-%d} ({(b - a).days + 1} dias)")


def _crisis_lines(
    found: list[Anomaly],
    have: set[datetime],
    t0: datetime,
    t1: datetime,
    first_judged: datetime,
    value_of: Callable[[Anomaly], str],
) -> list[str]:
    """Whether each known crisis inside the period was flagged within 3 days, and how."""
    out: list[str] = []
    for name, first in KNOWN_CRISES:
        start_dt = datetime(first.year, first.month, first.day, tzinfo=UTC)
        if not t0 <= start_dt < t1:
            continue
        span = [start_dt + timedelta(days=k) for k in range(4)]
        hit = [a for a in found if start_dt <= a.day <= span[-1]]
        if hit:
            best = max(
                hit,
                key=lambda a: (a.level is AnomalyLevel.ALERT, a.what != PEG_SPIKE, abs(a.value)),
            )
            seen = (
                f"marcada ({best.level.value}) em {best.day:%d/%m}: {best.what}, {value_of(best)}"
            )
        elif start_dt < first_judged:
            seen = "sem dados suficientes (antes do primeiro dia julgado)"
        elif not all(d in have for d in span if d < t1):
            seen = "sem dados suficientes (faltam velas nesses dias)"
        else:
            seen = "NÃO marcada"
        out.append(f"- {name} ({first:%d/%m/%Y}): {seen}")
    return out


def _echo_peg_lists(found: list[Anomaly], value_of: Callable[[Anomaly], str]) -> None:
    """Stablecoin pair: isolated spikes and days that closed away from 1, 5 largest each."""
    spikes = [a for a in found if a.what == PEG_SPIKE]
    typer.echo(f"Picos isolados (fecharam perto de 1, ficam em atenção): {len(spikes)}")
    for a in sorted(spikes, key=lambda a: -a.value)[:5]:
        typer.echo(f"  - {a.day:%Y-%m-%d}: {value_of(a)}")
    closed = [a for a in found if a.what != PEG_SPIKE]
    typer.echo(f"Dias que fecharam longe de 1: {len(closed)}")
    for a in sorted(closed, key=lambda a: -a.value)[:5]:
        typer.echo(f"  - {a.day:%Y-%m-%d}: {value_of(a)} ({a.level.value})")


@monitor_app.command("anomalias")
def monitor_anomalies(
    symbol: str = typer.Option("BTCUSDT", help="Par (velas diárias já baixadas)"),
    start: str = typer.Option("2020-01", help="Primeiro mês, formato AAAA-MM"),
    end: str = typer.Option("2026-11", help="Último mês (inclusive), formato AAAA-MM"),
) -> None:
    """Dias muito fora do normal (preço, volume ou par de stablecoins), comparando só com o
    passado, e se as crises conhecidas aparecem. Só leitura; não conta como tentativa."""
    symbol = symbol.strip().upper()
    t0, t1 = _period(start, end)
    stable = symbol in STABLE_PAIRS
    # Price/volume needs ANOMALY_WINDOW past days: stored bars before the start warm it up.
    warm = timedelta(days=0 if stable else ANOMALY_WINDOW + 30)
    bars = load_bars(instrument_id(EXCHANGE, symbol), BarInterval.D1)
    if not bars.is_empty():
        bars = bars.filter((pl.col("open_time") >= t0 - warm) & (pl.col("open_time") < t1))
    shown = bars.filter(pl.col("open_time") >= t0) if not bars.is_empty() else bars
    if shown.is_empty():
        typer.echo(
            f"ERRO: sem velas diárias de {symbol} no período. Rode antes:"
            f" uv run ci data download {symbol} --interval 1d --start {start} --end {end}"
        )
        raise typer.Exit(code=1)
    all_days: list[datetime] = bars["open_time"].to_list()
    days: list[datetime] = shown["open_time"].to_list()
    if stable:
        found = peg_anomalies(
            all_days, bars["low"].to_list(), bars["high"].to_list(), bars["close"].to_list()
        )
        first_judged = all_days[0]
        rule = (
            "mínima ou máxima do dia a mais de 0,5% de 1; o nível vem do fechamento"
            " (a mais de 0,5% de 1 = atenção, 2% = alerta); se o dia fechou perto de 1, é só"
            " um pico isolado e fica em atenção"
        )
    else:
        found = price_volume_anomalies(
            all_days, bars["close"].to_list(), bars["quote_volume"].to_list()
        )
        first_judged = all_days[ANOMALY_WINDOW + 1] if len(all_days) > ANOMALY_WINDOW + 1 else t1
        rule = (
            "variação do dia ou volume a mais de 3 desvios (atenção) ou 4 desvios (alerta)"
            f" do normal dos {ANOMALY_WINDOW} dias anteriores"
        )
    found = [a for a in found if a.day >= t0]
    typer.echo(f"Dias anormais de {symbol}, {days[0]:%Y-%m-%d} a {days[-1]:%Y-%m-%d}")
    typer.echo(f"Regra: {rule}. Cada dia é comparado só com o passado.")
    if first_judged > days[0]:
        before = "" if stable else f" (precisa de {ANOMALY_WINDOW} dias de histórico antes)"
        typer.echo(
            f"Primeiro dia julgado: {first_judged:%Y-%m-%d}{before}; para julgar desde o"
            f" início, baixe velas de alguns meses antes de {start}"
        )
    _echo_holes(shown, t1)
    eps = anomaly_episodes(found)
    alerts = [e for e in eps if any(a.level is AnomalyLevel.ALERT for a in e)]
    typer.echo(
        f"Episódios: {len(eps)} (com alerta: {len(alerts)}); dias marcados:"
        f" {len({a.day for a in found})} de {len(days)}"
    )

    def value_of(a: Anomaly) -> str:
        if not stable:
            return f"{pt(a.value, 1)} desvios"
        where = "extremo do dia" if a.what == PEG_SPIKE else "fechou"
        return f"{where} a {pt(a.value * 100, 1)}% de 1"

    if stable:
        _echo_peg_lists(found, value_of)

    typer.echo("")
    typer.echo("Episódios com alerta:")
    for e in alerts:
        kinds = sorted({a.what for a in e})
        worst = max(e, key=lambda a: abs(a.value))
        typer.echo(
            f"- {e[0].day:%Y-%m-%d} a {e[-1].day:%Y-%m-%d}: {', '.join(kinds)}"
            f" (pior: {value_of(worst)})"
        )
    if not alerts:
        typer.echo("- nenhum")
    typer.echo("")
    typer.echo("Crises conhecidas no período (o detector deveria marcar até 3 dias depois):")
    for line in _crisis_lines(found, set(days), t0, t1, first_judged, value_of):
        typer.echo(line)
