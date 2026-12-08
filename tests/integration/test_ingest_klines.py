from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.market import BarInterval
from crypto_intel.data.connectors.binance_vision import BinanceVisionClient
from crypto_intel.data.ingest.klines import ingest_monthly_klines, load_bars, summarize_bars
from crypto_intel.interfaces import cli

MakeClient = Callable[..., BinanceVisionClient]
CLOCK = SimulatedClock(datetime(2026, 12, 8, tzinfo=UTC))


def test_end_to_end_ingest(make_vision_client: MakeClient, tmp_path: Path) -> None:
    report = ingest_monthly_klines(
        make_vision_client(),
        CLOCK,
        symbol="btcusdt",
        interval=BarInterval.H1,
        start=date(2024, 12, 1),
        end=date(2025, 2, 1),
        root=tmp_path,
    )
    assert report.months_requested == 3
    assert report.months_downloaded == 2
    assert report.months_missing == ["2025-02"]
    assert report.bars_written == 48

    bars = load_bars("BINANCE:BTCUSDT", BarInterval.H1, tmp_path)
    summary = summarize_bars(bars, BarInterval.H1)
    assert summary.rows == 48
    # fixtures hold only the first 24h of each month: one gap from 2024-12-02 to 2025-01-01
    assert summary.gaps == 1
    assert summary.missing_bars == 720


def test_ingest_is_idempotent(make_vision_client: MakeClient, tmp_path: Path) -> None:
    kwargs = {
        "symbol": "BTCUSDT",
        "interval": BarInterval.H1,
        "start": date(2025, 1, 1),
        "end": date(2025, 1, 1),
        "root": tmp_path,
    }
    ingest_monthly_klines(make_vision_client(), CLOCK, **kwargs)  # type: ignore[arg-type]
    again = ingest_monthly_klines(make_vision_client(), CLOCK, **kwargs)  # type: ignore[arg-type]
    assert again.months_already_present == 1
    assert load_bars("BINANCE:BTCUSDT", BarInterval.H1, tmp_path).height == 24


def test_cli_download_and_summary(
    make_vision_client: MakeClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "BinanceVisionClient", make_vision_client)
    runner = CliRunner()
    result = runner.invoke(
        cli.app, ["data", "download", "BTCUSDT", "--start", "2025-01", "--end", "2025-01"]
    )
    assert result.exit_code == 0, result.output
    assert "Candles normalizados: 24" in result.output
    summary = runner.invoke(cli.app, ["data", "summary", "BTCUSDT"])
    assert summary.exit_code == 0, summary.output
    assert "Candles: 24" in summary.output
    assert "Lacunas: 0" in summary.output


def test_cli_rejects_bad_month() -> None:
    result = CliRunner().invoke(
        cli.app, ["data", "download", "BTCUSDT", "--start", "jan", "--end", "2025-01"]
    )
    assert result.exit_code != 0
