"""M2 through the CLI: point-in-time universe, full engine, benchmarks and validation."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.data.ingest.universe import universe_dir
from crypto_intel.data.universe import UNIVERSE_SCHEMA
from crypto_intel.interfaces import cli
from tests.integration.test_m1 import ROOT, START, setup_data


def write_universe(root: Path, months: int = 16) -> None:
    rows: list[dict[str, object]] = []
    for k in range(months):
        at = datetime(
            START.year + (START.month - 1 + k) // 12,
            (START.month - 1 + k) % 12 + 1,
            1,
            tzinfo=START.tzinfo,
        )
        members = ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT"]
        for rank, inst in enumerate(members, 1):
            rows.append(
                {
                    "rebalance_time": at,
                    "available_time": at,
                    "rank": rank,
                    "instrument_id": inst,
                    "adv_usdt": 1e9,
                    "history_days": 400,
                }
            )
    folder = universe_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema=UNIVERSE_SCHEMA).write_parquet(folder / "history.parquet")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_data(tmp_path)
    return tmp_path


def test_cli_m2_needs_the_universe(env: Path) -> None:
    run = CliRunner()
    out = run.invoke(cli.app, ["backtest", "strategy", "--strategy", "m2"])
    assert out.exit_code == 1 and "ci universe build" in out.output


def test_cli_m2_backtest(env: Path) -> None:
    write_universe(env)
    run = CliRunner()
    args = ["backtest", "strategy", "--strategy", "m2", "--start", "2024-01", "--end", "2025-03"]
    result = run.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "m2-momentum v1 em universo point-in-time (2 moedas" in out
    assert "Cesta igual do universo (sem custos)" in out
    assert "Comprar e segurar BTC" in out
    assert "Execuções no candle da decisão: 0" in out
    assert "tentativa nº 1 de 'm2-momentum'" in out


def test_cli_validate_m2(env: Path) -> None:
    write_universe(env)
    run = CliRunner()
    args = ["research", "validate", "--strategy", "m2", "--start", "2024-01", "--end", "2025-03"]
    result = run.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Rodando as 27 variações da M2" in out
    assert "Validação da M2" in out and "velas diárias" in out
    for title in ("Deflated Sharpe", "(PBO)", "Walk-forward", "Monte Carlo"):
        assert title in out
    assert "Conclusão: a M2" in out


def test_universe_months_are_point_in_time(env: Path) -> None:
    write_universe(env, months=3)
    t0 = START + timedelta(days=15)  # mid-January: January's universe is in force
    months, insts = cli._m2_universe(t0, START + timedelta(days=70))  # pyright: ignore[reportPrivateUsage]
    assert [m.start for m in months] == [START, START.replace(month=2), START.replace(month=3)]
    assert insts == ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT"]
