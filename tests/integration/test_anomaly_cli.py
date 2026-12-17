"""`ci monitor anomalias`: reads stored daily bars, lists alert episodes and says whether
known crises inside the period were flagged."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.live import merge_bars
from crypto_intel.data.normalize.klines import normalize_klines, raw_klines_frame
from crypto_intel.interfaces import cli
from tests.integration.test_m1 import ROOT, ms

DAY0 = datetime(2022, 1, 1, tzinfo=UTC)
N = 400
FTX = (datetime(2022, 11, 8, tzinfo=UTC) - DAY0).days


def write_bars(root: Path, symbol: str, ohlc: list[tuple[float, float, float, float]]) -> None:
    rows: list[list[object]] = []
    for i, (o, h, lo, c) in enumerate(ohlc):
        t = DAY0 + timedelta(days=i)
        vol = 1e8 * (1 + 0.1 * math.cos(i)) * (20 if i == FTX else 1)
        rows.append(
            [ms(t), f"{o}", f"{h}", f"{lo}", f"{c}", "1000", ms(t + timedelta(days=1)) - 1,
             f"{vol:.2f}", 9, "1", "1", "0"]
        )  # fmt: skip
    bars = normalize_klines(
        raw_klines_frame(rows),
        source="test",
        instrument_id=f"BINANCE:{symbol}",
        interval=BarInterval.D1,
        ingest_time=DAY0,
    )
    merge_bars(root, f"BINANCE:{symbol}", BarInterval.D1, bars)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    closes = [20000 * (1 + 0.01 * math.sin(i)) * (0.75 if i >= FTX else 1) for i in range(N)]
    write_bars(tmp_path, "BTCUSDT", [(c, c * 1.01, c * 0.99, c) for c in closes])
    peg = [(1.0, 1.0004, 0.9996, 1.0)] * N
    peg[(datetime(2023, 1, 20, tzinfo=UTC) - DAY0).days] = (1.0, 1.0, 0.96, 0.99)
    write_bars(tmp_path, "USDCUSDT", peg)
    return tmp_path


ARGS = ["--start", "2022-01", "--end", "2023-01"]


def test_price_crisis_is_flagged(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["monitor", "anomalias", "--symbol", "btcusdt", *ARGS])
    assert out.exit_code == 0, out.output
    assert "Dias anormais de BTCUSDT, 2022-01-01 a 2023-01-31" in out.output
    assert "- 2022-11-08 a 2022-11-08: queda fora do normal, volume fora do normal" in out.output
    assert "- FTX (08/11/2022): marcada (alerta)" in out.output
    assert "- LUNA/UST (09/05/2022): NÃO marcada" in out.output
    assert "COVID" not in out.output  # outside the period


def test_stablecoin_pair_uses_the_peg_rule(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["monitor", "anomalias", "--symbol", "USDCUSDT", *ARGS])
    assert out.exit_code == 0, out.output
    assert "a mais de 0,5% de 1" in out.output
    assert "- 2023-01-20 a 2023-01-20: par de stablecoins longe de 1 (pior: 4,0% de 1)" in (
        out.output
    )
    assert "Episódios: 1 (com alerta: 1)" in out.output


def test_missing_bars(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["monitor", "anomalias", "--symbol", "SOLUSDT", *ARGS])
    assert out.exit_code == 1
    assert "uv run ci data download SOLUSDT --interval 1d --start 2022-01 --end 2023-01" in (
        out.output
    )
