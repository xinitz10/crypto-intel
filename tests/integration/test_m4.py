"""M4 through the CLI: daily candles, stored funding read point-in-time, full engine,
benchmarks and validation."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.core.market import instrument_id
from crypto_intel.data.ingest.binance_vision import USDM_EXCHANGE, normalized_dataset_dir
from crypto_intel.interfaces import cli
from tests.integration.test_m1 import DAYS, ROOT, START, setup_data
from tests.integration.test_m2 import write_universe

LAG = timedelta(seconds=2)


def write_funding(root: Path, symbol: str, rate: float) -> None:
    """Funding every 8 hours over the whole period (open interest only marks the contract)."""
    times = [START + timedelta(hours=8 * k) for k in range(DAYS * 3)]
    for dataset, column, values in (
        ("funding", "funding_rate", [rate] * len(times)),
        ("metrics", "open_interest", [1000.0] * len(times)),
    ):
        folder = normalized_dataset_dir(root, dataset, instrument_id(USDM_EXCHANGE, symbol))
        folder.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(
            {"event_time": times, "available_time": [t + LAG for t in times], column: values},
            schema={
                "event_time": pl.Datetime("us", "UTC"),
                "available_time": pl.Datetime("us", "UTC"),
                column: pl.Float64,
            },
        ).write_parquet(folder / "all.parquet")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_data(tmp_path)
    write_universe(tmp_path)
    return tmp_path


ARGS = ["--strategy", "m4", "--start", "2024-01", "--end", "2025-03"]


def test_cli_m4_needs_funding(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["backtest", "strategy", *ARGS])
    assert out.exit_code == 1, out.output
    assert "ci data posicionamento" in out.output


def test_cli_m4_backtest(env: Path) -> None:
    write_funding(env, "ETHUSDT", -0.0001)  # crowd short on ETH; BTC has no funding stored
    result = CliRunner().invoke(cli.app, ["backtest", "strategy", *ARGS])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Moedas com dados do mercado futuro guardados: 1 de 2" in out
    assert "m4-squeeze v1 em universo point-in-time (2 moedas" in out
    assert "Trades fechados: 0" not in out  # ETH's uptrend is bought
    assert "Cesta igual do universo (sem custos)" in out
    assert "M1 (BTC e ETH, mesmo período)" in out
    assert "Execuções no candle da decisão: 0" in out
    assert "tentativa nº 1 de 'm4-squeeze'" in out


def test_cli_validate_m4(env: Path) -> None:
    write_funding(env, "ETHUSDT", -0.0001)
    result = CliRunner().invoke(cli.app, ["research", "validate", *ARGS])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Rodando as 27 variações da M4" in out
    assert "Validação da M4" in out and "velas diárias" in out
    assert "Conclusão: a M4" in out
