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


def write_bars(
    root: Path,
    symbol: str,
    ohlc: list[tuple[float, float, float, float]],
    first: datetime = DAY0,
    skip: range = range(0),
) -> None:
    rows: list[list[object]] = []
    for i, (o, h, lo, c) in enumerate(ohlc):
        if i in skip:
            continue
        t = first + timedelta(days=i)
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
    # ETH only from 2022-03-01: LUNA (09/05/2022) falls inside the 90-day warm-up
    eth_first = datetime(2022, 3, 1, tzinfo=UTC)
    write_bars(tmp_path, "ETHUSDT", [(c, c * 1.01, c * 0.99, c) for c in closes], eth_first)
    peg = [(1.0, 1.0004, 0.9996, 1.0)] * N
    peg[(datetime(2023, 1, 20, tzinfo=UTC) - DAY0).days] = (1.0, 1.0, 0.96, 0.97)
    peg[(datetime(2022, 6, 1, tzinfo=UTC) - DAY0).days] = (1.0, 1.0, 0.5, 1.0)  # lone trade
    write_bars(tmp_path, "USDCUSDT", peg, skip=range(FTX - 2, FTX + 6))
    return tmp_path


ARGS = ["--start", "2022-01", "--end", "2023-01"]


def test_price_crisis_is_flagged(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["monitor", "anomalias", "--symbol", "btcusdt", *ARGS])
    assert out.exit_code == 0, out.output
    assert "Dias anormais de BTCUSDT, 2022-01-01 a 2023-01-31" in out.output
    assert "Primeiro dia julgado: 2022-04-02 (precisa de 90 dias" in out.output
    assert "AVISO" not in out.output
    assert "- 2022-11-08 a 2022-11-08: queda fora do normal, volume fora do normal" in out.output
    assert "- FTX (08/11/2022): marcada (alerta) em 08/11: queda fora do normal, -" in out.output
    assert "- LUNA/UST (09/05/2022): NÃO marcada" in out.output
    assert "COVID" not in out.output  # outside the period


def test_stored_bars_before_the_start_warm_up_the_detector(env: Path) -> None:
    args = ["--start", "2022-05", "--end", "2023-01"]
    out = CliRunner().invoke(cli.app, ["monitor", "anomalias", "--symbol", "BTCUSDT", *args])
    assert out.exit_code == 0, out.output
    assert "Dias anormais de BTCUSDT, 2022-05-01 a 2023-01-31" in out.output
    assert "Primeiro dia julgado" not in out.output
    assert "- FTX (08/11/2022): marcada (alerta)" in out.output


def test_crisis_in_the_warm_up_is_not_called_missed(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["monitor", "anomalias", "--symbol", "ETHUSDT", *ARGS])
    assert out.exit_code == 0, out.output
    assert "Primeiro dia julgado: 2022-05-31" in out.output
    assert "- LUNA/UST (09/05/2022): sem dados suficientes (antes do primeiro dia julgado)" in (
        out.output
    )


def test_stablecoin_pair_uses_the_peg_rule(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["monitor", "anomalias", "--symbol", "USDCUSDT", *ARGS])
    assert out.exit_code == 0, out.output
    assert "a mais de 0,5% de 1" in out.output
    assert "AVISO: 8 dias sem vela no período (1 buraco):" in out.output
    assert "  - 2022-11-06 a 2022-11-13 (8 dias)" in out.output
    assert "- 2023-01-20 a 2023-01-20: fechou longe de 1 (pior: fechou a 3,0% de 1)" in out.output
    assert "Episódios: 2 (com alerta: 1)" in out.output  # the lone trade is only "atenção"
    assert "Picos isolados (fecharam perto de 1, ficam em atenção): 1" in out.output
    assert "  - 2022-06-01: extremo do dia a 50,0% de 1" in out.output
    assert "Dias que fecharam longe de 1: 1" in out.output
    assert "  - 2023-01-20: fechou a 3,0% de 1 (alerta)" in out.output
    assert "- FTX (08/11/2022): sem dados suficientes (faltam velas nesses dias)" in out.output
    assert "- LUNA/UST (09/05/2022): NÃO marcada" in out.output


def test_missing_bars(env: Path) -> None:
    out = CliRunner().invoke(cli.app, ["monitor", "anomalias", "--symbol", "SOLUSDT", *ARGS])
    assert out.exit_code == 1
    assert "uv run ci data download SOLUSDT --interval 1d --start 2022-01 --end 2023-01" in (
        out.output
    )
