"""`ci research evento`: event days known at the close, returns after them, and one
registry attempt per horizon."""

from __future__ import annotations

import math
from datetime import timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.data.ingest.sentiment import fear_greed_path
from crypto_intel.data.normalize.sentiment import FEAR_GREED_SCHEMA
from crypto_intel.interfaces import cli
from crypto_intel.reporting.registry import trial_counts, verify
from tests.integration.test_anomaly_cli import DAY0, FTX, N, write_bars
from tests.integration.test_m1 import ROOT

FEAR_DAYS = (100, 101, 102, 200, 300)  # the first three are one stretch: one event


def write_fear_greed(root: Path) -> None:
    ds = [DAY0 + timedelta(days=i) for i in range(N)]
    label = ["Extreme Fear" if i in FEAR_DAYS else "Neutral" for i in range(N)]
    path = fear_greed_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "event_time": ds,
            "available_time": [d + timedelta(minutes=5) for d in ds],
            "ingest_time": [DAY0] * N,
            "value": [10 if c == "Extreme Fear" else 50 for c in label],
            "classification": label,
        },
        schema=FEAR_GREED_SCHEMA,
    ).write_parquet(path)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    closes = [20000 * (1 + 0.01 * math.sin(i)) * (0.75 if i >= FTX else 1) for i in range(N)]
    write_bars(tmp_path, "BTCUSDT", [(c, c * 1.01, c * 0.99, c) for c in closes])
    return tmp_path


ARGS = ["--start", "2022-01", "--end", "2023-01", "--horizontes", "1,7"]


def test_crash_days(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["research", "evento", "--tipo", "queda", *ARGS])
    assert out.exit_code == 0, out.output
    assert "Evento: queda (dia de queda fora do normal" in out.output
    assert "Eventos: 1; contados 1" in out.output
    assert "Dias: 08/11/2022" in out.output
    assert "com menos de 10 eventos não dá para concluir" in out.output
    assert "Registro de experimentos: 2 tentativas (uma por horizonte)" in out.output
    entries = verify(env / "research")
    assert trial_counts(entries)["evento:queda"] == 2


def test_extreme_fear_counts_the_first_day_of_each_stretch(env: Path) -> None:
    write_fear_greed(env)
    out = CliRunner().invoke(cli.app, ["research", "evento", "--tipo", "medo-extremo", *ARGS])
    assert out.exit_code == 0, out.output
    # the label of day d is published 5 minutes after it starts, so it is known at d's close
    assert "Eventos: 3; contados 3" in out.output
    assert "Dias: 11/04/2022, 20/07/2022, 28/10/2022" in out.output


def test_missing_data_and_unknown_event(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["research", "evento", "--tipo", "medo-extremo", *ARGS])
    assert out.exit_code == 1 and "ci data medo-ganancia" in out.output
    out = CliRunner().invoke(cli.app, ["research", "evento", "--tipo", "xyz", *ARGS])
    assert out.exit_code == 1 and "evento desconhecido" in out.output
    out = CliRunner().invoke(
        cli.app, ["research", "evento", "--tipo", "queda", "--symbol", "SOLUSDT", *ARGS]
    )
    assert out.exit_code == 1 and "uv run ci data download SOLUSDT" in out.output
