"""Monthly sales in BRL against the R$ 35 mil exemption (F4.09b; DECISIONS_LOG #3 and #15).

Alerts only, never blocks. The ceiling adds up the robot's sales and Fellipe's personal
sales in the same Brazilian calendar month (America/Sao_Paulo). Conservative count (#15):
every sale of a coin for USDT counts as a sale, at its gross value. The robot's values are
in USDT and are converted with the USDT/BRL price of the hour of the sale; personal sales
are typed in BRL by Fellipe (the robot cannot see his own trades).

Each threshold (70%, 90%) alerts once per month; the record of what was already sent lives
in ``data/fiscal/sales_alerts.json`` so a restart never repeats an alert.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from crypto_intel.core.clock import ensure_utc
from crypto_intel.data.storage import atomic_write

BRT = ZoneInfo("America/Sao_Paulo")
FISCAL_DIR = "fiscal"
PERSONAL_FILE = "personal_sales.json"
ALERTS_FILE = "sales_alerts.json"
CENTS = Decimal("0.01")


class SalesError(ValueError):
    """Bad input (unknown month, missing USDT/BRL price): fail closed, never guess."""


@dataclass(frozen=True)
class RobotSale:
    """One sale of the robot: when it filled and its gross value in USDT."""

    time: datetime
    value_usdt: Decimal


@dataclass(frozen=True)
class MonthSales:
    month: str  # "2026-12"
    robot_brl: Decimal
    personal_brl: Decimal
    ceiling_brl: Decimal

    @property
    def total_brl(self) -> Decimal:
        return self.robot_brl + self.personal_brl

    @property
    def used(self) -> Decimal:
        """Fraction of the ceiling already used (0.7 = 70%)."""
        return self.total_brl / self.ceiling_brl if self.ceiling_brl else Decimal(0)


def month_of(t: datetime) -> str:
    return ensure_utc(t).astimezone(BRT).strftime("%Y-%m")


def _check_month(month: str) -> str:
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise SalesError(f"mês inválido: {month!r} (use AAAA-MM)")
    return month


def robot_sales_brl(
    sales: Iterable[RobotSale], month: str, usdt_brl: Callable[[datetime], Decimal | None]
) -> Decimal:
    """Robot sales of ``month`` in BRL. A sale with no USDT/BRL price stops the count."""
    total = Decimal(0)
    for sale in sales:
        if month_of(sale.time) != month:
            continue
        rate = usdt_brl(sale.time)
        if rate is None or rate <= 0:
            raise SalesError(f"sem cotação USDT/BRL para a venda de {sale.time.isoformat()}")
        total += sale.value_usdt * rate
    return total.quantize(CENTS, ROUND_HALF_UP)


def _fiscal_dir(root: Path) -> Path:
    return root / FISCAL_DIR


def load_personal(root: Path) -> dict[str, Decimal]:
    path = _fiscal_dir(root) / PERSONAL_FILE
    if not path.is_file():
        return {}
    raw: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    return {m: Decimal(v) for m, v in raw.items()}


def set_personal(root: Path, month: str, value_brl: Decimal) -> None:
    """Record Fellipe's own sales of ``month`` (replaces the previous number of that month)."""
    if value_brl < 0:
        raise SalesError("o valor das vendas pessoais não pode ser negativo")
    data = load_personal(root)
    data[_check_month(month)] = value_brl.quantize(CENTS, ROUND_HALF_UP)
    out = {m: str(v) for m, v in sorted(data.items())}
    atomic_write(
        _fiscal_dir(root) / PERSONAL_FILE,
        lambda p: p.write_text(json.dumps(out, indent=1), encoding="utf-8"),
    )


def month_sales(
    root: Path,
    month: str,
    ceiling_brl: Decimal,
    robot: Iterable[RobotSale] = (),
    usdt_brl: Callable[[datetime], Decimal | None] | None = None,
) -> MonthSales:
    robot_list = list(robot)
    if robot_list and usdt_brl is None:
        raise SalesError("há vendas do robô, mas nenhuma cotação USDT/BRL")
    robot_brl = robot_sales_brl(robot_list, month, usdt_brl) if usdt_brl else Decimal(0)
    personal = load_personal(root).get(_check_month(month), Decimal(0))
    return MonthSales(month, robot_brl, personal, ceiling_brl)


def new_alerts(root: Path, sales: MonthSales, thresholds: Sequence[Decimal]) -> list[Decimal]:
    """Thresholds crossed and not yet alerted this month; records them as alerted."""
    path = _fiscal_dir(root) / ALERTS_FILE
    sent: dict[str, list[str]] = (
        json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    )
    done = {Decimal(x) for x in sent.get(sales.month, [])}
    fresh = [t for t in sorted(thresholds) if sales.used >= t and t not in done]
    if fresh:
        sent[sales.month] = sorted({str(t) for t in done | set(fresh)})
        atomic_write(path, lambda p: p.write_text(json.dumps(sent, indent=1), encoding="utf-8"))
    return fresh


def brl(value: Decimal) -> str:
    """R$ 1.234,56"""
    text = f"{value.quantize(CENTS, ROUND_HALF_UP):,.2f}"
    return "R$ " + text.replace(",", "_").replace(".", ",").replace("_", ".")


def describe(sales: MonthSales) -> str:
    pct = (sales.used * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)
    return (
        f"Vendas de {sales.month}: {brl(sales.total_brl)} de {brl(sales.ceiling_brl)}"
        f" ({str(pct).replace('.', ',')}%); robô {brl(sales.robot_brl)},"
        f" pessoais {brl(sales.personal_brl)}"
    )


def alert_text(sales: MonthSales, threshold: Decimal) -> str:
    pct = int(threshold * 100)
    return (
        f"⚠️ Vendas do mês passaram de {pct}% do teto da isenção."
        f" {describe(sales)}. É só um aviso: nada foi bloqueado."
    )
