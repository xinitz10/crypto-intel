"""Daily market report (F3.07): a Markdown page per day, built from fixed templates.

Content comes only from the stored snapshot of the last closed day (the same bytes
as ``ci research snapshot``), the regime history and the data-health check. No LLM.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from crypto_intel.data.storage import atomic_write_bytes
from crypto_intel.intelligence.narrative import DIMENSION_NAME, REGIME_TEXT, lower_name
from crypto_intel.intelligence.snapshot import MarketStateSnapshot
from crypto_intel.reporting.external_features import external_freshness
from crypto_intel.reporting.market_state import MarketData, days_available, freshness, snapshot_for

DISPLAY_TZ = ZoneInfo("America/Sao_Paulo")
BIG_MOVE = 20.0  # score change (points) worth mentioning in "what changed"


@dataclass(frozen=True)
class DailyReport:
    day: str  # last closed candle day it describes (UTC)
    markdown: str
    snapshot: MarketStateSnapshot


def _br(day: str) -> str:
    y, m, d = day.split("-")
    return f"{d}/{m}/{y}"


def _move(asset: dict[str, Any], feature: str) -> str:
    x = asset["features"].get(feature)
    if x is None:
        return "n/d"
    change = (math.exp(x) - 1) * 100
    return f"{change:+.1f}%".replace(".", ",")


def _cell(d: dict[str, Any] | None) -> str:
    return "n/d" if d is None else f"{d['score']:+.0f} ({d['confidence_label']})"


def _regime(asset: dict[str, Any]) -> str | None:
    reg: dict[str, Any] = asset.get("regime") or {}
    code: str | None = reg.get("regime")
    return code


def _changes(today: dict[str, Any], before: dict[str, Any]) -> list[str]:
    prev = {a["instrument"]: a for a in before["assets"]}
    out: list[str] = []
    for a in today["assets"]:
        pair = a["instrument"].split(":")[1]
        b = prev.get(a["instrument"])
        if b is None:
            continue
        ra = _regime(a)
        rb = _regime(b)
        if ra != rb and ra and rb:
            out.append(f"{pair}: regime mudou de {REGIME_TEXT[rb]} para **{REGIME_TEXT[ra]}**.")
        for code, label in DIMENSION_NAME.items():
            da, db = a["dimensions"].get(code), b["dimensions"].get(code)
            if da is None or db is None:
                continue
            delta = da["score"] - db["score"]
            if abs(delta) >= BIG_MOVE:
                out.append(
                    f"{pair}: {lower_name(label)} foi de {db['score']:+.0f} para"
                    f" {da['score']:+.0f} ({delta:+.0f} pontos)."
                )
    return out


def build_daily_report(
    data: MarketData, instruments: list[str], now: datetime, root: Path | None = None
) -> DailyReport:
    days = days_available(data)
    day = days[-1]
    snap = snapshot_for(data, day)
    payload: dict[str, Any] = snap.payload
    local = now.astimezone(DISPLAY_TZ)
    lines = [
        f"# Relatório diário de {local:%d/%m/%Y}: mercado até {_br(day)}",
        "",
        f"Gerado em {local:%d/%m/%Y %H:%M} (horário de Brasília) com as velas diárias até"
        f" o fechamento de {_br(day)} (00:00 UTC do dia seguinte, 21:00 em Brasília). Só"
        " leitura; nenhuma ordem foi enviada.",
        "",
        "## Resumo",
        "",
        payload["text"],
        "",
        "## Por ativo",
        "",
        "| Ativo | Preço no dia | Preço em 7 dias | Regime | Tendência | Volatilidade"
        " | Pressão compradora |",
        "|---|---|---|---|---|---|---|",
    ]
    for a in payload["assets"]:
        reg: dict[str, Any] = a.get("regime") or {}
        code: str | None = reg.get("regime")
        days_txt = "1 dia" if reg.get("days") == 1 else f"{reg.get('days')} dias"
        regime = f"{REGIME_TEXT[code]} ({days_txt})" if code else "n/d"
        dims = a["dimensions"]
        lines.append(
            f"| {a['instrument'].split(':')[1]} | {_move(a, 'ret_1d')} | {_move(a, 'ret_7d')}"
            f" | {regime} | {_cell(dims.get('trend'))}"
            f" | {_cell(dims.get('volatility'))} | {_cell(dims.get('buy_pressure'))} |"
        )
    m = payload["market"]
    lines.append(
        f"| Mercado (média simples) | | | | {_cell(m.get('trend'))}"
        f" | {_cell(m.get('volatility'))} | {_cell(m.get('buy_pressure'))} |"
    )
    lines += [
        "",
        "Notas de -100 a +100 comparando com o passado do próprio ativo;"
        " entre parênteses, a confiança.",
        "",
    ]
    lines += _outside_price(payload)
    for a in payload["assets"]:
        lines += [a["text"], ""]
    prev_day = days[-2] if len(days) > 1 else None
    lines += [
        f"## O que mudou em relação a {_br(prev_day)}" if prev_day else "## O que mudou",
        "",
    ]
    changes = _changes(payload, snapshot_for(data, prev_day).payload) if prev_day else []
    lines += [f"- {c}" for c in changes] or [
        f"- Nenhuma mudança de regime nem de nota acima de {BIG_MOVE:.0f} pontos."
    ]
    lines += ["", "## Saúde dos dados", ""]
    fresh = freshness(data, instruments, now)
    for row in fresh.iter_rows(named=True):
        lines.append(
            f"- {row['ativo'].split(':')[1]}: última vela"
            f" {_br(row['ultima_vela']) if row['ultima_vela'] else '—'},"
            f" {row['status']}"
        )
    outside = external_freshness(now, root)
    lines += [f"- {label}: {text}" for label, text in outside]
    lines += [
        "",
        f"As notas usam só o que já era conhecido no fechamento de {_br(day)}; um dado medido"
        " depois disso entra no relatório de amanhã.",
    ]
    if (fresh["status"] != "em dia").any() or any("atrasado" in t for _, t in outside):
        lines += [
            "",
            "**Atenção:** dados atrasados; o relatório pode não refletir o mercado"
            " de hoje. Veja o painel para os comandos de atualização.",
        ]
    lines += [
        "",
        "---",
        f"Retrato v{payload['schema_version']} · SHA-256 {snap.sha256} · método"
        f" {payload['method_hash']}.",
        "Isto descreve o mercado com base no passado; não é recomendação de compra ou venda.",
        "",
    ]
    return DailyReport(day, "\n".join(lines), snap)


def report_path(root: Path, now: datetime) -> Path:
    return root / "reports" / "daily" / f"{now.astimezone(DISPLAY_TZ):%Y-%m-%d}.md"


def save_daily_report(report: DailyReport, root: Path, now: datetime) -> Path:
    path = report_path(root, now)
    atomic_write_bytes(path, report.markdown.encode())
    return path


OUTSIDE_PRICE = (
    ("sentiment", "Humor (+ = ganância)"),
    ("liquidity", "Stablecoins (+ = dinheiro entrando)"),
    ("valuation", "MVRV (+ = caro)"),
    ("exchange_flows", "Fluxo às corretoras (+ = moedas entrando)"),
)
SOURCES_NOTE = (
    "Humor e stablecoins valem para o mercado todo, por isso são iguais em todos os ativos."
    " MVRV negativo quer dizer preço baixo comparado com os últimos 4 anos do próprio ativo,"
    " não que ele vai subir. n/d = menos de 1 ano de valores já conhecidos na época (cada dia"
    " só usa o que estava publicado naquele dia), ou dado não baixado. O fluxo às corretoras"
    " foi republicado pela Coin Metrics em 2026, então só deve ter nota a partir de abril de"
    " 2027 no BTC e setembro de 2027 no ETH."
    "\n\nFontes: índice de Medo e Ganância da Alternative.me; dinheiro em stablecoins da"
    " DefiLlama; MVRV e fluxo às corretoras da Coin Metrics Community Data (licença CC BY-NC"
    " 4.0, uso não comercial)."
)


def _outside_price(payload: dict[str, Any]) -> list[str]:
    """Table with the dimensions from data outside the price (F5.02)."""
    lines = [
        "## Dados de fora do preço",
        "",
        "| Ativo | " + " | ".join(label for _, label in OUTSIDE_PRICE) + " |",
        "|---|" + "---|" * len(OUTSIDE_PRICE),
    ]
    for a in payload["assets"]:
        dims = a["dimensions"]
        lines.append(
            f"| {a['instrument'].split(':')[1]} | "
            + " | ".join(_cell(dims.get(code)) for code, _ in OUTSIDE_PRICE)
            + " |"
        )
    m = payload["market"]
    lines.append(
        "| Mercado (média simples) | "
        + " | ".join(_cell(m.get(code)) for code, _ in OUTSIDE_PRICE)
        + " |"
    )
    return [*lines, "", SOURCES_NOTE, ""]
