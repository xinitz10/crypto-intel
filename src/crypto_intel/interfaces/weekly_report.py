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
from crypto_intel.interfaces.paper import STATUS_FILE, session_dir
from crypto_intel.interfaces.paper_report import BRT, load_history, max_drawdown
from crypto_intel.reporting.registry import RegistryError, attempts
from crypto_intel.reporting.registry import verify as verify_registry

WEEK = timedelta(days=7)
SYMBOLS = ("BTCUSDT", "ETHUSDT")
PEG_LOG = Path("monitor") / "usdt_peg.jsonl"
NO_DATA = "sem dado"
MAX_AGE = timedelta(days=3)  # a daily value older than this is shown as old
ROBOTS = {
    "m1": "M1, segue a tendência de BTC e ETH (velas diárias)",
    "c1": "C1, compra rompimentos de curto prazo (velas de 4 horas)",
    "t1": "T1, exercitador: só testa as ordens, não é estratégia",
}
MOOD = {
    "Extreme Fear": "medo extremo",
    "Fear": "medo",
    "Neutral": "neutro",
    "Greed": "ganância",
    "Extreme Greed": "ganância extrema",
}


@dataclass(frozen=True)
class WeeklyReport:
    week: str  # last day of the week covered (Brasília), e.g. 2026-12-16
    text: str


@dataclass
class _Flags:
    problems: list[str]


def _pct(x: float, digits: int = 1) -> str:
    return f"{x * 100:+.{digits}f}%".replace(".", ",")


def _num(x: Decimal) -> str:
    return f"{x:.2f}".replace(".", ",")


def _brt(t: datetime) -> str:
    return f"{t.astimezone(BRT):%d/%m %H:%M}"


def _day(t: datetime, now: datetime) -> str:
    """When a daily value was measured, flagged when it is old."""
    when = f"{t.astimezone(BRT):%d/%m}"
    return f"dia {when}" if now - t <= MAX_AGE else f"VELHO, dia {when}: rode ci data"


def _capitals(root: Path) -> dict[str, Decimal]:
    try:
        status = json.loads((session_dir(root) / STATUS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(s["key"]): Decimal(str(s["capital"])) for s in status.get("strategies", [])}


def _training(root: Path, start: datetime, now: datetime, flags: _Flags) -> list[str]:
    rounds = [
        r
        for r in load_history(root).rounds
        if start <= ensure_utc(datetime.fromisoformat(str(r["at"]))) <= now
    ]
    lines = ["## Treino (dinheiro de mentira, preços reais)"]
    if not rounds:
        flags.problems.append("o treino não rodou nesta semana")
        return [*lines, f"Nenhuma rodada nesta semana ({NO_DATA})."]
    ok = sum(1 for r in rounds if r.get("ok"))
    if ok < len(rounds):
        flags.problems.append(f"{len(rounds) - ok} rodadas do treino com problema")
    lines.append(f"Rodadas: {len(rounds)} ({ok} ok, {len(rounds) - ok} com problema).")
    top = max(int(r.get("kill_level", 0)) for r in rounds)
    lines.append(f"Nível mais alto do botão de emergência: {top} (0 = normal).")
    if top > 0:
        flags.problems.append(f"o botão de emergência chegou ao nível {top}")
    capitals = _capitals(root)
    for key in sorted({k for r in rounds for k in r.get("equity", {})}):
        series = [Decimal(str(r["equity"][key])) for r in rounds if key in r.get("equity", {})]
        trades = [int(r.get("trades", {}).get(key, 0)) for r in rounds]
        first, last = series[0], series[-1]
        change = float(last / first - 1) if first else 0.0
        start_cap = capitals.get(key)
        since = (
            f"; desde o início: {_num(start_cap)} -> {_num(last)}"
            f" ({_pct(float(last / start_cap - 1), 2)})"
            if start_cap
            else ""
        )
        lines.append(
            f"- {ROBOTS.get(key, key)}: na semana {_num(first)} -> {_num(last)} USDT"
            f" ({_pct(change, 2)}){since}. Maior queda na semana {_num(max_drawdown(series))}%;"
            f" operações fechadas na semana: {max(trades) - min(trades)}"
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
        mood = MOOD.get(str(fg["classification"][-1]), str(fg["classification"][-1]))
        lines.append(
            f"- Medo e Ganância (0 = pânico, 100 = euforia): {fg['value'][-1]} ({mood};"
            f" {_day(fg['event_time'][-1], now)}); uma semana antes: {fg['value'][-8]}"
        )
    else:
        lines.append(f"- Medo e Ganância: {NO_DATA}")
    st = load_stablecoin_supply(root).filter(pl.col("available_time") <= now).sort("event_time")
    pts = list(zip(st["available_time"].to_list(), st["usd_pegged"].to_list(), strict=True))
    lines.append(f"- Dinheiro em stablecoins: {_week_change(pts, now)}")
    oc = load_onchain(root).filter(
        (pl.col("metric") == "CapMVRVCur") & (pl.col("available_time") <= now)
    )
    lines.append(
        "- MVRV (preço dividido pelo custo médio de quem tem a moeda; abaixo de 1, em média"
        " quem tem a moeda está no prejuízo):"
    )
    for asset in ("btc", "eth"):
        part = oc.filter(pl.col("asset") == asset).sort("event_time")
        value = (
            f"{part['value'][-1]:.2f}".replace(".", ",") + f" ({_day(part['event_time'][-1], now)})"
            if part.height
            else NO_DATA
        )
        lines.append(f"  - {asset.upper()}: {value}")
    lines.append("Só descrição: nenhum desses dados mostrou antecipar o preço (estudo de 16/12).")
    return lines


def _usdt(root: Path, start: datetime, now: datetime, flags: _Flags) -> list[str]:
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
        flags.problems.append("o USDT não foi conferido nesta semana")
        return [*lines, f"Nenhuma conferência nesta semana ({NO_DATA}). Rode: ci monitor usdt"]
    worst = max(rows, key=lambda r: Decimal(r["deviation"]) if r["deviation"] else Decimal(9))
    bad = [r for r in rows if r["level"] in ("BREACH", "UNKNOWN")]
    lines.append(f"Conferências: {len(rows)}; com problema ou sem dado: {len(bad)}.")
    if bad:
        flags.problems.append(f"{len(bad)} conferências do USDT com problema ou sem dado")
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
    names = attempts(week)
    lines.append(
        f"Tentativas registradas: {sum(names.values())} (cada uma deixa mais difícil uma"
        " ideia nova passar no teste de sorte):"
    )
    lines += [f"- {_attempt_name(n)}: {c}" for n, c in sorted(names.items())]
    return lines


def _attempt_name(name: str) -> str:
    if name.startswith("fator:"):
        return f"estudo do dado {name.removeprefix('fator:')} (uma tentativa por horizonte)"
    return f"estratégia {name.split('-', maxsplit=1)[0].upper()} ({name})"


def _waiting_items(status_json: Path) -> list[dict[str, Any]] | None:
    try:
        items = json.loads(status_json.read_text(encoding="utf-8")).get("waiting", [])
    except (OSError, ValueError):
        return None
    return list(items)


def _waiting(items: list[dict[str, Any]] | None) -> list[str]:
    lines = ["## Esperando por você"]
    if items is None:
        return [*lines, NO_DATA]
    if not items:
        return [*lines, "Nada."]
    return [*lines, *(f"- {i.get('title', '')}: {i.get('detail', '')}" for i in items)]


def _summary(flags: _Flags, waiting: list[dict[str, Any]] | None) -> list[str]:
    if flags.problems:
        first = "Atenção: " + "; ".join(flags.problems) + "."
    else:
        first = "Tudo certo: o treino rodou sem problema e o USDT ficou perto de 1 dólar."
    if waiting:
        second = f"Você tem {len(waiting)} pendência(s) no fim do relatório; nenhuma é urgente."
    else:
        second = "Nada depende de você agora."
    return ["## Resumo", first, second]


def build_weekly_report(root: Path, now: datetime, status_json: Path) -> WeeklyReport:
    start = now - WEEK
    week = f"{now.astimezone(BRT):%Y-%m-%d}"
    flags = _Flags(problems=[])
    training = _training(root, start, now, flags)
    market = _market(root, now)
    usdt = _usdt(root, start, now, flags)
    research = _research(root, start, now)
    waiting = _waiting_items(status_json)
    title = f"{start.astimezone(BRT):%d/%m} a {now.astimezone(BRT):%d/%m}"
    parts = [
        [
            f"# Relatório da semana de {title}",
            "",
            f"De {_brt(start)} a {_brt(now)} (Brasília). Só leitura de arquivos guardados;"
            " nada foi baixado.",
        ],
        _summary(flags, waiting),
        training,
        market,
        usdt,
        research,
        _waiting(waiting),
    ]
    return WeeklyReport(week, "\n\n".join("\n".join(p) for p in parts))


def weekly_report_path(root: Path, week: str) -> Path:
    return root / "reports" / "weekly" / f"{week}.md"


def save_weekly_report(report: WeeklyReport, root: Path) -> Path:
    path = weekly_report_path(root, report.week)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report.text + "\n", encoding="utf-8")
    return path
