"""Weekly report (F5.06): every section from stored files, "sem dado" when missing,
scheduled on Mondays at 08:15 in São Paulo."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.interfaces import cli
from crypto_intel.interfaces.paper import HISTORY_FILE, session_dir
from crypto_intel.interfaces.scheduler import build_scheduler, weekly_trigger
from crypto_intel.interfaces.weekly_report import (
    build_weekly_report,
    weekly_report_path,
)
from crypto_intel.reporting.registry import Entry, record
from tests.integration.test_factor_cli import write_fear_greed
from tests.integration.test_m1 import END, ROOT, setup_data
from tests.integration.test_m5 import DAY0, N, write_macro

NOW = END  # the synthetic candles end here
STATUS = {"waiting": [{"title": "Chave do FRED", "detail": "sem pressa"}]}


def write_history(root: Path) -> None:
    folder = session_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    lines: list[dict[str, object]] = []
    for h in range(0, 24 * 10, 6):  # 10 days, one line every 6 hours
        at = NOW - timedelta(days=10) + timedelta(hours=h)
        lines.append(
            {
                "at": at.isoformat(),
                "ok": h != 198,
                "kill_level": 0,
                "equity": {"t1": str(2000 - h / 10), "m1": "4000"},
                "trades": {"t1": h // 24, "m1": 0},
            }
        )
    (folder / HISTORY_FILE).write_text("\n".join(json.dumps(x) for x in lines) + "\n")


def write_peg(root: Path) -> None:
    path = root / "monitor" / "usdt_peg.jsonl"
    path.parent.mkdir(parents=True)
    rows = [
        {"checked_at": (NOW - timedelta(days=20)).isoformat(), "level": "OK", "deviation": "0.05"},
        {"checked_at": (NOW - timedelta(days=2)).isoformat(), "level": "OK", "deviation": "0.0013"},
        {
            "checked_at": (NOW - timedelta(days=1)).isoformat(),
            "level": "WATCH",
            "deviation": "0.012",
        },
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")


def test_full_report(tmp_path: Path) -> None:
    setup_data(tmp_path)
    write_fear_greed(tmp_path)
    write_macro(tmp_path)
    write_history(tmp_path)
    write_peg(tmp_path)
    record(Entry(NOW - timedelta(days=1), "fator:mvrv", {"h": "1"}, "ok"), tmp_path / "research")
    record(Entry(NOW - timedelta(days=30), "m5", {"v": "1"}, "ok"), tmp_path / "research")
    status = tmp_path / "STATUS.json"
    status.write_text(json.dumps(STATUS))
    rep = build_weekly_report(tmp_path, NOW, status)
    text = rep.text
    assert rep.week == "2025-04-24"  # last day covered, Brasília
    assert "# Relatório da semana de 17/04 a 24/04" in text
    assert "Atenção: 1 rodadas do treino com problema." in text
    assert "Você tem 1 pendência(s)" in text
    assert "Rodadas: 28 (27 ok, 1 com problema)" in text  # only the last 7 days
    assert "- T1, exercitador: só testa as ordens" in text
    assert "operações fechadas na semana: 6" in text
    assert "- BTCUSDT: " in text and "BTCUSDT: sem dado" not in text
    assert "Medo e Ganância (0 = pânico, 100 = euforia): " in text
    assert "  - BTC: " in text and "VELHO" not in text
    assert "Conferências: 2; com problema ou sem dado: 0." in text  # the old one is out
    assert "Maior distância de 1 dólar: 1,20%" in text
    research = text.split("## Pesquisa")[1].split("##")[0]
    assert "estudo do dado mvrv (uma tentativa por horizonte): 1" in research
    assert "m5" not in research
    assert "- Chave do FRED: sem pressa" in text


def test_empty_folder_says_no_data(tmp_path: Path) -> None:
    text = build_weekly_report(tmp_path, NOW, tmp_path / "missing.json").text
    assert "Nenhuma rodada nesta semana" in text
    assert "Atenção: o treino não rodou nesta semana; o USDT não foi conferido" in text
    assert "BTCUSDT: sem dado" in text and "Medo e Ganância: sem dado" in text
    assert "Rode: ci monitor usdt" in text
    assert "Nenhuma tentativa nova." in text
    assert "## Esperando por você\nsem dado" in text


def test_cli_saves_the_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    result = CliRunner().invoke(cli.app, ["report", "semanal"])
    assert result.exit_code == 0, result.output
    assert "# Relatório da semana de" in result.output and "Relatório salvo em" in result.output
    assert list((tmp_path / "reports" / "weekly").glob("*.md"))
    assert weekly_report_path(tmp_path, "2026-W51").name == "2026-W51.md"


def test_scheduled_on_mondays_0815_sao_paulo() -> None:
    sunday = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    nxt: Any = weekly_trigger().get_next_fire_time(None, sunday)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    assert nxt.astimezone(UTC) == datetime(2026, 12, 21, 11, 15, tzinfo=UTC)
    job: Any = build_scheduler(SimulatedClock(sunday)).get_job("weekly_report")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    assert job is not None and job.max_instances == 1


def test_old_factor_study_counts_per_horizon_and_old_values_are_flagged(tmp_path: Path) -> None:
    write_fear_greed(tmp_path)
    record(
        Entry(NOW - timedelta(days=1), "fator:mvrv", {"horizontes": "1,7,30"}, "ok"),
        tmp_path / "research",
    )
    text = build_weekly_report(tmp_path, NOW, tmp_path / "x.json").text
    assert "Tentativas registradas: 3" in text
    late = DAY0 + timedelta(days=N + 30)  # the synthetic Fear & Greed stopped a month ago
    old = build_weekly_report(tmp_path, late, tmp_path / "x.json").text
    assert "VELHO, dia" in old and "rode ci data" in old
