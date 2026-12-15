"""``ci fiscal``: monthly sales against the R$ 35 mil exemption (F4.09b). Alerts only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import typer

from crypto_intel.core.clock import Clock, SystemClock
from crypto_intel.core.config import load_config
from crypto_intel.core.market import BarInterval, instrument_id
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.ingest.binance_vision import EXCHANGE, load_bars
from crypto_intel.data.ingest.live import repair_gaps
from crypto_intel.data.storage import data_dir
from crypto_intel.execution.oms import OrderManager
from crypto_intel.interfaces import telegram
from crypto_intel.interfaces.paper import ORDERS_FILE, session_dir
from crypto_intel.risk.monthly_sales import (
    BRT,
    RobotSale,
    SalesError,
    alert_text,
    brl,
    describe,
    month_of,
    month_sales,
    new_alerts,
    robot_sales_brl,
    set_personal,
)

DEFAULT_CONFIG = Path("configs/base.yaml")
RATE_SYMBOL = "USDTBRL"  # Binance spot pair: price of 1 USDT in BRL
H1 = BarInterval.H1

fiscal_app = typer.Typer(help="Vendas do mês e o teto da isenção de R$ 35 mil (só avisos).")


def paper_sales(root: Path) -> list[RobotSale]:
    """Sales of the paper robot (fake money: shown as a test, never counted for tax)."""
    path = session_dir(root) / ORDERS_FILE
    if not path.is_file():
        return []
    oms = OrderManager.load(path)
    return [
        RobotSale(o.intent.event_time, o.filled_notional)
        for o in oms.orders.values()
        if o.intent.side.value == "SELL" and o.filled_notional > 0
    ]


def usdt_brl_rates(
    root: Path, clock: Clock, since: datetime, market: BinanceMarketClient | None = None
) -> dict[datetime, Decimal]:
    """Hourly USDT/BRL closes from ``since`` (downloads what is missing)."""
    if market is not None:
        repair_gaps(
            market,
            clock,
            RATE_SYMBOL,
            interval=H1,
            lookback=clock.now() - since + H1.duration * 2,
            root=root,
        )
    bars = load_bars(instrument_id(EXCHANGE, RATE_SYMBOL), H1, root)
    if not bars.height:
        return {}
    return {
        t: Decimal(str(c))
        for t, c in zip(bars["open_time"].to_list(), bars["close"].to_list(), strict=True)
    }


def _month_start(month: str) -> datetime:
    return datetime.strptime(month, "%Y-%m").replace(tzinfo=BRT).astimezone(UTC)


@fiscal_app.command("pessoal")
def fiscal_personal(
    mes: str = typer.Option(..., "--mes", help="Mês no formato AAAA-MM, ex.: 2026-12"),
    valor: str = typer.Option(..., "--valor", help="Total das suas vendas no mês, em reais"),
) -> None:
    """Anota as suas vendas pessoais do mês (o robô não enxerga a sua conta)."""
    try:
        value = Decimal(valor.replace(".", "").replace(",", ".") if "," in valor else valor)
        set_personal(data_dir(), mes, value)
    except (InvalidOperation, SalesError) as exc:
        typer.echo(f"Não anotei: {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo(f"Anotado: vendas pessoais de {mes} = {brl(value)}.")


@fiscal_app.command("vendas")
def fiscal_sales(
    mes: str = typer.Option("", "--mes", help="Mês AAAA-MM (padrão: o mês atual)"),
    treino: bool = typer.Option(
        False, "--treino", help="Mostra também as vendas do robô de treino (não contam)."
    ),
    avisar: bool = typer.Option(False, "--avisar", help="Manda ao Telegram os avisos novos."),
) -> None:
    """Soma as vendas do mês (robô em modo real + pessoais) e compara com o teto."""
    clock = SystemClock()
    month = mes or month_of(clock.now())
    project = load_config(DEFAULT_CONFIG)
    ceiling = project.fiscal.alerta_vendas_mensais_brl
    root = data_dir()
    try:
        # the robot has no real-money mode yet: its real sales are zero until Phase 8
        sales = month_sales(root, month, ceiling)
    except SalesError as exc:
        typer.echo(f"Erro: {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo(describe(sales))
    typer.echo("Robô em dinheiro real: ainda não existe (Fase 8); conta R$ 0,00.")
    if treino:
        _show_training(root, clock, month)
    fresh = new_alerts(root, sales, project.fiscal.alerta_vendas_limiares)
    for threshold in fresh:
        text = alert_text(sales, threshold)
        typer.echo(text)
        if avisar:
            try:
                telegram.send_alert(text)
            except (telegram.TelegramNotConfiguredError, telegram.TelegramError) as exc:
                typer.echo(f"Telegram não recebeu o aviso ({type(exc).__name__}).")


def _show_training(root: Path, clock: Clock, month: str) -> None:
    sales = [s for s in paper_sales(root) if month_of(s.time) == month]
    if not sales:
        typer.echo("Treino (dinheiro de mentira): nenhuma venda neste mês.")
        return
    start = _month_start(month) - timedelta(hours=1)
    rates = usdt_brl_rates(root, clock, start, BinanceMarketClient())

    def rate(t: datetime) -> Decimal | None:
        hour = t.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        return rates.get(hour) or rates.get(hour - H1.duration)

    try:
        value = robot_sales_brl(sales, month, rate)
    except SalesError as exc:
        typer.echo(f"Treino: não deu para converter em reais ({exc}).")
        return
    typer.echo(
        f"Treino (dinheiro de mentira, NÃO conta para o imposto): {len(sales)} vendas,"
        f" {brl(value)} pela cotação USDT/BRL da hora."
    )
