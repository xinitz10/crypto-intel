"""Final report of the paper training (F4.12): what the robot did in the 14 days.

Reads ``status.json`` (days counted) and ``history.jsonl`` (one line per round) and writes a
plain pt-BR text. The verdict follows DECISIONS_LOG #17/#18: 14 days counted, 14 full days
since the start (the count goes by UTC date, so it alone could close after ~12.5 real days)
and no serious failure (a divergence between the journal and the replay). Everything else
(late data, exchange errors, the PC off) is listed so that a person can judge it.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from crypto_intel.core.clock import ensure_utc
from crypto_intel.interfaces.paper import (
    HISTORY_FILE,
    STATUS_FILE,
    TRAINING_DAYS,
    Session,
    session_dir,
)

BRT = ZoneInfo("America/Sao_Paulo")
ROUND_GAP = timedelta(minutes=75)  # rounds are hourly: a longer gap means the robot was off


@dataclass
class History:
    rounds: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    broken_lines: int = 0  # e.g. the PC lost power in the middle of a write


def load_history(root: Path) -> History:
    path = session_dir(root) / HISTORY_FILE
    out = History()
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        try:
            out.rounds.append(json.loads(raw))
        except ValueError:
            out.broken_lines += 1
    out.rounds.sort(key=lambda r: str(r["at"]))
    return out


def _at(r: dict[str, Any]) -> datetime:
    return ensure_utc(datetime.fromisoformat(str(r["at"])))


def _brt(t: datetime) -> str:
    return t.astimezone(BRT).strftime("%d/%m %H:%M")


def _hours(d: timedelta) -> str:
    h = d.total_seconds() / 3600
    return f"{h:.1f}".replace(".", ",") + " h"


def stopped_periods(rounds: list[dict[str, Any]], now: datetime) -> list[tuple[datetime, datetime]]:
    """Stretches longer than ``ROUND_GAP`` with no round (robot or PC off)."""
    times = [_at(r) for r in rounds]
    gaps = [(a, b) for a, b in pairwise(times) if b - a > ROUND_GAP]
    if times and now - times[-1] > ROUND_GAP:
        gaps.append((times[-1], now))
    return gaps


def max_drawdown(values: list[Decimal]) -> Decimal:
    """Largest fall from a previous peak, in % (0 when it never fell)."""
    peak, worst = Decimal(0), Decimal(0)
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            worst = max(worst, (peak - v) / peak * 100)
    return worst


def _strategy_lines(
    session: Session, status: dict[str, Any], rounds: list[dict[str, Any]]
) -> list[str]:
    lines: list[str] = []
    keys = sorted({k for r in rounds for k in r.get("equity", {})})
    # the starting money, not the first round in the history: the history file can begin
    # after the robot already traded (it was added while the training was running)
    capitals = {
        str(st["key"]): Decimal(str(st["capital"]))
        for st in status.get("strategies", [])
        if "key" in st and "capital" in st
    }
    if _at(rounds[0]) - session.start > ROUND_GAP:
        lines.append(
            f"O histórico por rodada começa em {_brt(_at(rounds[0]))}; o resultado de cada"
            " estratégia conta a partir do dinheiro com que ela começou."
        )
    for key in keys:
        series = [Decimal(r["equity"][key]) for r in rounds if key in r.get("equity", {})]
        if key in capitals:
            series = [capitals[key], *series]
        trades = max(int(r.get("trades", {}).get(key, 0)) for r in rounds)
        first, last = series[0], series[-1]
        change = (last / first - 1) * 100 if first else Decimal(0)
        lines.append(
            f"- {key}: {first:.2f} -> {last:.2f} USDT ({change:+.2f}%), maior queda"
            f" {max_drawdown(series):.2f}%, operações fechadas: {trades}"
        )
    return lines


def training_report(
    session: Session, status: dict[str, Any], history: History, now: datetime
) -> str:
    rounds = history.rounds
    days = len(status.get("days_running", []))
    lines = [
        "# Relatório do treino (dinheiro de mentira, preços reais)",
        "",
        f"Início: {_brt(session.start)} (Brasília). Relatório de {_brt(now)}.",
        f"Dias com o robô rodando sem problema: {days} de {TRAINING_DAYS}.",
    ]
    if not rounds:
        lines.append("Ainda não há rodadas no histórico.")
        return "\n".join(lines)
    ok = sum(1 for r in rounds if r.get("ok"))
    lines.append(
        f"Rodadas registradas: {len(rounds)} ({ok} ok, {len(rounds) - ok} com problema),"
        f" de {_brt(_at(rounds[0]))} a {_brt(_at(rounds[-1]))}."
    )
    if history.broken_lines:
        lines.append(
            f"Linhas do histórico ilegíveis (PC desligado no meio): {history.broken_lines}."
        )

    divergences = Counter(d for r in rounds for d in r.get("divergences", []))
    data_errors = Counter(e for r in rounds for e in r.get("data_errors", []))
    top_level = max(int(r.get("kill_level", 0)) for r in rounds)
    stops = stopped_periods(rounds, now)

    lines += ["", "## Falhas"]
    serious = sum(divergences.values())
    lines.append(f"Falhas graves (o registro de ordens não bateu com o recálculo): {serious}.")
    lines += [f"- {n}x {d}" for d, n in divergences.most_common(10)]
    lines.append(
        f"Problemas de dados (vela atrasada, Binance fora do ar): {sum(data_errors.values())}."
    )
    lines += [f"- {n}x {e}" for e, n in data_errors.most_common(10)]
    lines.append(f"Nível mais alto do botão de emergência: {top_level}.")
    off = sum((b - a for a, b in stops), timedelta())
    lines.append(
        f"Períodos sem rodada (robô ou PC desligado): {len(stops)}, somando {_hours(off)}."
    )
    lines += [f"- {_brt(a)} a {_brt(b)} ({_hours(b - a)})" for a, b in stops[:10]]

    lines += ["", "## Estratégias"]
    lines += _strategy_lines(session, status, rounds)
    fills = sum(int(r.get("new_fills", 0)) for r in rounds)
    orders = sum(int(r.get("new_orders", 0)) for r in rounds)
    lines.append(f"Ordens simuladas: {orders}; execuções simuladas: {fills}.")

    lines += ["", "## Veredito (decisões nº 17 e 18)"]
    # days are counted by UTC date and the first one is partial, so 14 counted days can
    # come after ~12.5 real days: also require 14 full days since the start
    full_end = session.start + timedelta(days=TRAINING_DAYS)
    if days >= TRAINING_DAYS and now >= full_end and not divergences:
        lines.append(
            f"Critério atingido: {days} dias sem falha grave. O treino testou o sistema;"
            " M1 e C1 continuam sem aprovação para dinheiro real."
        )
    else:
        missing: list[str] = []
        if days < TRAINING_DAYS:
            missing.append(f"faltam {TRAINING_DAYS - days} dias contados")
        if now < full_end:
            missing.append(f"14 dias completos só em {_brt(full_end)} (Brasília)")
        if divergences:
            missing.append("houve falha grave: a contagem volta ao dia 1 depois de achar a causa")
        lines.append("Critério ainda não atingido: " + "; ".join(missing) + ".")
    return "\n".join(lines)


def build_report(root: Path, session: Session, now: datetime) -> str:
    path = session_dir(root) / STATUS_FILE
    status: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return training_report(session, status, load_history(root), now)
