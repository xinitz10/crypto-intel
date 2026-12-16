"""M5 through the CLI: daily candles, stored stablecoins and MVRV read point-in-time, full
engine, the M1 comparison and validation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.data.ingest.liquidity import stablecoin_supply_path
from crypto_intel.data.ingest.onchain import onchain_path
from crypto_intel.data.normalize.liquidity import STABLECOIN_SCHEMA
from crypto_intel.data.normalize.onchain import ONCHAIN_SCHEMA
from crypto_intel.interfaces import cli
from tests.integration.test_m1 import ROOT, setup_data

DAY0 = datetime(2023, 1, 1, tzinfo=UTC)
N = 900  # 2023-01-01 .. mid 2025


def write_macro(root: Path) -> None:
    days = [DAY0 + timedelta(days=i) for i in range(N)]
    path = stablecoin_supply_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "event_time": days,
            "available_time": [d + timedelta(days=1) for d in days],
            "ingest_time": [DAY0] * N,
            "usd_pegged": [1e9 * (1 + 0.001 * i) for i in range(N)],  # money coming in
        },
        schema=STABLECOIN_SCHEMA,
    ).write_parquet(path)
    rows = [
        {
            "asset": asset,
            "metric": "CapMVRVCur",
            "event_time": d,
            "available_time": d + timedelta(days=1, hours=3),
            "ingest_time": DAY0,
            "value": 1 + (i * 37 % 100) / 100,  # moves around its yearly band
            "status": None,
        }
        for asset in ("btc", "eth")
        for i, d in enumerate(days)
    ]
    path = onchain_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema=ONCHAIN_SCHEMA).write_parquet(path)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_data(tmp_path)
    return tmp_path


ARGS = ["--strategy", "m5", "--start", "2024-01", "--end", "2025-03"]


def test_cli_m5_needs_the_new_data(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["backtest", "strategy", *ARGS])
    assert out.exit_code == 1, out.output
    assert "ci data stablecoins e ci data blockchain" in out.output


def test_cli_m5_backtest(env: Path) -> None:
    write_macro(env)
    result = CliRunner().invoke(cli.app, ["backtest", "strategy", *ARGS])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "m5-liquidity v1" in out
    assert "Trades fechados: 0" not in out  # the uptrend is bought
    assert "M1 (BTC e ETH, mesmo período)" in out
    assert "Execuções no candle da decisão: 0" in out
    assert "tentativa nº 1 de 'm5-liquidity'" in out


def test_cli_validate_m5(env: Path) -> None:
    write_macro(env)
    result = CliRunner().invoke(cli.app, ["research", "validate", *ARGS])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Rodando as 27 variações da M5" in out
    assert "Validação da M5" in out and "velas diárias" in out
    assert "Conclusão: a M5" in out
