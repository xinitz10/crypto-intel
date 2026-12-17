"""`ci research defasagem`: lead-lag table and one registry attempt per lag."""

from __future__ import annotations

import math
import random
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.interfaces import cli
from crypto_intel.reporting.registry import trial_counts, verify
from tests.integration.test_anomaly_cli import N, write_bars
from tests.integration.test_m1 import ROOT


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    rng = random.Random(3)  # noqa: S311 - reproducible test data
    lead = [rng.gauss(0, 0.03) for _ in range(N)]
    noise = [rng.gauss(0, 0.003) for _ in range(N)]
    follow = [a + b for a, b in zip([0.0, *lead[:-1]], noise, strict=True)]  # a day later
    for sym, rets in (("BTCUSDT", lead), ("ETHUSDT", follow)):
        closes = [20000 * math.exp(sum(rets[: i + 1])) for i in range(N)]
        write_bars(tmp_path, sym, [(c, c * 1.01, c * 0.99, c) for c in closes])
    return tmp_path


ARGS = ["--start", "2022-01", "--end", "2023-01", "--defasagens", "2"]


def test_lead_of_one_day_is_found(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["research", "defasagem", *ARGS])
    assert out.exit_code == 0, out.output
    assert "Defasagem: BTCUSDT (líder) e ETHUSDT (seguidor), velas de 1d" in out.output
    assert "Período em comum: 2022-01-01 a 2023-01-31 (396 velas)" in out.output
    line = next(x for x in out.output.splitlines() if x.strip().startswith("1  BTCUSDT"))
    assert "0,99" in line
    assert "Defasagens com |t limpo| ≥ 3,0: 1 de 4" in out.output
    assert "Registro de experimentos: 4 tentativas (uma por defasagem)" in out.output
    assert trial_counts(verify(env / "research"))["defasagem:BTCUSDT>ETHUSDT:1d"] == 4


def test_missing_bars_and_bad_interval(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["research", "defasagem", "--seguidor", "SOLUSDT", *ARGS])
    assert out.exit_code == 1
    assert "uv run ci data download SOLUSDT --interval 1d" in out.output
    out = CliRunner().invoke(cli.app, ["research", "defasagem", "--interval", "3d", *ARGS])
    assert out.exit_code != 0 and "vela desconhecida" in out.output
