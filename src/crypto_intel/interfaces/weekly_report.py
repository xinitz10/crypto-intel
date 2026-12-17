"""Weekly report (F5.06, SPEC 12): the last 7 days in plain pt-BR, from stored files only.

Sections: the paper training (result per strategy in the week, operations, worst fall,
rounds with problems), the market (BTC and ETH in the week, Fear & Greed, stablecoins,
MVRV), the USDT monitor, research done in the week (each study is an attempt) and what is
waiting for Fellipe (``docs/STATUS.json``). Nothing is downloaded; a missing file becomes
"sem dado", never an error. Templates only (``ia.habilitada: false``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl

from crypto_intel.core.clock import ensure_utc
from crypto_intel.core.market import BarInterval, instrument_id
from crypto_intel.data.ingest.binance_vision import load_bars
from crypto_intel.data.ingest.liquidity import load_stablecoin_supply
from crypto_intel.data.ingest.onchain import load_onchain
from crypto_intel.data.ingest.sentiment import load_fear_greed
from crypto_intel.interfaces.paper_report import BRT, load_history, max_drawdown
from crypto_intel.reporting.registry import RegistryError
from crypto_intel.reporting.registry import verify as verify_registry

WEEK = timedelta(days=7)
SYMBOLS = ("BTCUSDT", "ETHUSDT")
PEG_LOG = Path("monitor") / "usdt_peg.jsonl"
NO_DATA = "sem dado"


@dataclass(frozen=True)
class WeeklyReport:
    week: str  # ISO week, e.g. 2026-W51
    text: str


def _pct(x: float) -> str:
    return f"{x * 100:+.1f}%".replace(".", ",")


def _num(x: Decimal) -> str:
    return f"{x:.2f}".replace(".", ",")


def _brt(t: datetime) -> str:
    return f"{t.astimezone(BRT):%d/%m %H:%M}"


def _training(root: Path, start: datetime, now: datetime) -> list[str]:
    rounds = [
        r
        for r in load_history(root).rounds
        if start <= ensure_utc(datetime.fromisoformat(str(r["at"]))) <= now
    ]
    lines = ["## Treino (dinheiro de mentira, preços reais)"]
    if not rounds:
        return [*lines, f"Nenhuma rodada nesta semana ({NO_DATA})."]
    ok = sum(1 for r in rounds if r.get("ok"))
    lines.append(f"Rodadas: {len(rounds)} ({ok} ok, {len(rounds) - ok} com problema).")
    top = max(int(r.get("kill_level", 0)) for r in rounds)
    lines.append(f"Nível mais alto do botão de emergência: {top}.")
    for key in sorted({k for r in rounds for k in r.get("equity", {})}):
        series = [Decimal(str(r["equity"][key])) for r in rounds if key in r.get("equity", {})]
        trades = [int(r.get("trades", {}).get(key, 0)) for r in rounds]
        first, last = series[0], series[-1]
        change = float(last / first - 1) if first else 0.0
        lines.append(
            f"- {key}: {_num(first)} -> {_num(last)} USDT ({_pct(change)}), maior queda na semana"
            f" {_num(max_drawdown(series))}%, operações fechadas na semana:"
            f" {max(trades) - min(trades)}"
        )
    return lines


def _closes(symbol: str, root: Path, now: datetime) -> list[tuple[datetime, float]]:
    bars = load_bars(instrument_id("BINANCE", symbol), BarInterval.D1, root)
    if bars.is_empty():
        return []
    bars = bars.filter(pl.col("available_time") <= now)
    return list(zip(bars["available_time"].to_list(), bars["close"].to_list(), strict=True))


def _week_change(series: list[tuple[datetime, float]], now: datetime) -> str:
    if not series:
        return NO_DATA
    last_t, last = series[-1]
    before = [v for t, v in series if t <= last_t - WEEK]
    if not before or now - last_t > timedelta(days=3):
        return NO_DATA
    return f"{_pct(last / before[-1] - 1)} (até {_brt(last_t)})"


def _market(root: Path, now: datetime) -> list[str]:
    lines = ["## Mercado na semana"]
    for sym in SYMBOLS:
        lines.append(f"- {sym}: {_week_change(_closes(sym, root, now), now)}")
    fg = load_fear_greed(root).filter(pl.col("available_time") <= now).sort("event_time")
    if fg.height >= 8:  # today and a week ago
        lines.append(
            f"- Medo e Ganância: {fg['value'][-1]} ({fg['classification'][-1]});"
            f" uma semana antes: {fg['value'][-8]}"
        )
    else:
        lines.append(f"- Medo e Ganância: {NO_DATA}")
    st = load_stablecoin_supply(root).filter(pl.col("available_time") <= now).sort("event_time")
    pts = list(zip(st["available_time"].to_list(), st["usd_pegged"].to_list(), strict=True))
    lines.append(f"- Dinheiro em stablecoins: {_week_change(pts, now)}")
    oc = load_onchain(root).filter(
        (pl.col("metric") == "CapMVRVCur") & (pl.col("available_time") <= now)
    )
    for asset in ("btc", "eth"):
        part = oc.filter(pl.col("asset") == asset).sort("event_time")
        value = f"{part['value'][-1]:.2f}".replace(".", ",") if part.height else NO_DATA
        lines.append(f"- MVRV do {asset.upper()}: {value}")
    lines.append("Só descrição: nenhum desses dados mostrou antecipar o preço (estudo de 17/12).")
    return lines


def _usdt(root: Path, start: datetime, now: datetime) -> list[str]:
    lines = ["## USDT (o dólar digital do caixa)"]
    path = root / PEG_LOG
    rows: list[dict[str, Any]] = []
    if path.is_file():
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if start <= ensure_utc(datetime.fromisoformat(str(row["checked_at"]))) <= now:
                rows.append(row)
    if not rows:
        return [*lines, f"Nenhuma conferência nesta semana ({NO_DATA}). Rode: ci monitor usdt"]
    worst = max(rows, key=lambda r: Decimal(r["deviation"]) if r["deviation"] else Decimal(9))
    bad = [r for r in rows if r["level"] in ("BREACH", "UNKNOWN")]
    lines.append(f"Conferências: {len(rows)}; com problema ou sem dado: {len(bad)}.")
    dev = worst["deviation"]
    shown = f"{float(Decimal(dev)) * 100:.2f}%".replace(".", ",") if dev else NO_DATA
    when = _brt(ensure_utc(datetime.fromisoformat(str(worst["checked_at"]))))
    lines.append(f"Maior distância de 1 dólar: {shown} ({when}).")
    return lines


def _research(root: Path, start: datetime, now: datetime) -> list[str]:
    lines = ["## Pesquisa na semana"]
    try:
        entries = verify_registry(root / "research")
    except RegistryError as exc:
        return [*lines, f"Registro de experimentos com problema: {exc}."]
    week = [
        e
        for e in entries
        if start <= ensure_utc(datetime.fromisoformat(str(e["recorded_at"]))) <= now
    ]
    if not week:
        return [*lines, "Nenhuma tentativa nova."]
    names: dict[str, int] = {}
    for e in week:
        names[str(e["strategy"])] = names.get(str(e["strategy"]), 0) + 1
    lines.append(
        f"Tentativas registradas: {len(week)} (todas contam no teste de sorte das próximas ideias):"
    )
    lines += [f"- {n}: {c}" for n, c in sorted(names.items())]
    return lines


def _waiting(status_json: Path) -> list[str]:
    lines = ["## Esperando por você"]
    try:
        items = json.loads(status_json.read_text(encoding="utf-8")).get("waiting", [])
    except (OSError, ValueError):
        return [*lines, NO_DATA]
    if not items:
        return [*lines, "Nada."]
    return [*lines, *(f"- {i.get('title', '')}: {i.get('detail', '')}" for i in items)]


def build_weekly_report(root: Path, now: datetime, status_json: Path) -> WeeklyReport:
    start = now - WEEK
    iso = now.astimezone(BRT).isocalendar()
    week = f"{iso.year}-W{iso.week:02d}"
    parts = [
        [
            f"# Relatório semanal {week}",
            "",
            f"De {_brt(start)} a {_brt(now)} (Brasília). Só leitura de arquivos guardados.",
        ],
        _training(root, start, now),
        _market(root, now),
        _usdt(root, start, now),
        _research(root, start, now),
        _waiting(status_json),
    ]
    return WeeklyReport(week, "\n\n".join("\n".join(p) for p in parts))


def weekly_report_path(root: Path, week: str) -> Path:
    return root / "reports" / "weekly" / f"{week}.md"


def save_weekly_report(report: WeeklyReport, root: Path) -> Path:
    path = weekly_report_path(root, report.week)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report.text + "\n", encoding="utf-8")
    return path
