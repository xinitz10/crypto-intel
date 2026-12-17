"""`ci research fator`: reads the stored factor point-in-time, prints IC by horizon and
records the study as an attempt of the project."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.data.ingest.sentiment import fear_greed_path
from crypto_intel.data.normalize.sentiment import FEAR_GREED_SCHEMA
from crypto_intel.interfaces import cli
from crypto_intel.reporting.registry import trial_counts, verify
from tests.integration.test_m1 import ROOT, setup_data
from tests.integration.test_m5 import DAY0, N, write_macro


def write_fear_greed(root: Path) -> None:
    days = [DAY0 + timedelta(days=i) for i in range(N)]
    path = fear_greed_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "event_time": days,
            "available_time": [d + timedelta(days=1) for d in days],
            "ingest_time": [DAY0] * N,
            "value": [(i * 7) % 100 for i in range(N)],
            "classification": ["x"] * N,
        },
        schema=FEAR_GREED_SCHEMA,
    ).write_parquet(path)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    setup_data(tmp_path)
    return tmp_path


ARGS = ["--start", "2024-01", "--end", "2025-03", "--horizontes", "1,7"]


def test_needs_the_factor_data(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["research", "fator", "--fator", "medo-ganancia", *ARGS])
    assert out.exit_code == 1 and "ci data medo-ganancia" in out.output


def test_unknown_factor_and_mvrv_only_for_btc_eth(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["research", "fator", "--fator", "xyz", *ARGS])
    assert out.exit_code == 1 and "fator desconhecido" in out.output
    out = CliRunner().invoke(
        cli.app, ["research", "fator", "--fator", "mvrv", "--symbol", "SOLUSDT", *ARGS]
    )
    assert out.exit_code == 1 and "só existe para BTC e ETH" in out.output


@pytest.mark.parametrize("name", ["medo-ganancia", "stablecoins-30d", "mvrv"])
def test_factor_report(env: Path, name: str) -> None:
    write_fear_greed(env)
    write_macro(env)
    result = CliRunner().invoke(cli.app, ["research", "fator", "--fator", name, *ARGS])
    assert result.exit_code == 0, result.output
    out = result.output
    assert f"Fator: {name}" in out and "contra o retorno futuro de BTCUSDT" in out
    assert "     1 d" in out and "     7 d" in out
    assert "olhar fatores também é uma tentativa" in out
    counts = trial_counts(verify(env / "research"))
    assert counts[f"fator:{name}"] == 2  # one attempt per horizon (1 and 7 days)
    assert "faixa do t" in out
