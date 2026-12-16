"""Backtests say on screen when stored candles have holes in the period (ETH 05/2022 case)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import polars as pl
import pytest

from crypto_intel.core.events import BarInterval
from crypto_intel.data.ingest.binance_vision import load_bars
from crypto_intel.data.ingest.live import merge_bars
from crypto_intel.interfaces import cli
from tests.integration.test_m1 import START, setup_data

ETH = "BINANCE:ETHUSDT"


def test_hole_in_stored_candles_is_reported_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    full = tmp_path / "full"
    setup_data(full)
    bars = load_bars(ETH, BarInterval.D1, full)
    holed = bars.filter(
        (pl.col("open_time") < START + timedelta(days=5))
        | (pl.col("open_time") >= START + timedelta(days=8))
    )
    root = tmp_path / "holed"
    merge_bars(root, ETH, BarInterval.D1, holed)
    btc = "BINANCE:BTCUSDT"
    merge_bars(root, btc, BarInterval.D1, load_bars(btc, BarInterval.D1, full))
    monkeypatch.setenv("CI_DATA_DIR", str(root))
    end = START + timedelta(days=20)
    insts = [btc, ETH]
    cli._warn_gaps(insts, BarInterval.D1, START, end)  # pyright: ignore[reportPrivateUsage]
    cli._warn_gaps(insts, BarInterval.D1, START, end)  # pyright: ignore[reportPrivateUsage]
    out = capsys.readouterr().out
    assert out.count("AVISO") == 1
    assert "ETHUSDT tem 3 vela(s) de 1d faltando" in out
    assert "ci data download ETHUSDT --interval 1d" in out
    first = START + timedelta(days=5)
    last = START + timedelta(days=7)
    assert f"de {first:%Y-%m-%d} a {last:%Y-%m-%d}, inclusive" in out
