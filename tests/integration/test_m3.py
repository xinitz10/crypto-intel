"""M3 through the CLI: daily candles of the universe, full engine, benchmarks, validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.interfaces import cli
from tests.integration.test_m1 import ROOT, setup_data
from tests.integration.test_m2 import write_universe

ARGS = ["--strategy", "m3", "--start", "2024-01", "--end", "2025-03"]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_data(tmp_path)
    write_universe(tmp_path)
    return tmp_path


def test_cli_m3_backtest(env: Path) -> None:
    result = CliRunner().invoke(cli.app, ["backtest", "strategy", *ARGS])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "m3-relative v1 em universo point-in-time (2 moedas" in out
    assert "Comprar e segurar BTC" in out
    assert "Cesta igual do universo (sem custos)" in out
    assert "M4 (mesmo universo e período)" in out
    assert "Execuções no candle da decisão: 0" in out
    assert "tentativa nº 1 de 'm3-relative'" in out


def test_cli_validate_m3(env: Path) -> None:
    result = CliRunner().invoke(cli.app, ["research", "validate", *ARGS])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Rodando as 27 variações da M3" in out
    assert "Validação da M3" in out and "velas diárias" in out
    assert "Conclusão: a M3" in out
