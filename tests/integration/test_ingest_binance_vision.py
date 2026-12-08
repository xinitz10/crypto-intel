from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.market import BarInterval
from crypto_intel.data.connectors.binance_vision import BinanceVisionClient
from crypto_intel.data.ingest.binance_vision import (
    ingest_funding,
    ingest_klines,
    ingest_metrics,
    load_bars,
    load_funding,
    load_metrics,
    summarize_bars,
    summarize_funding,
    summarize_metrics,
)
from crypto_intel.interfaces import cli

MakeClient = Callable[..., BinanceVisionClient]
CLOCK = SimulatedClock(datetime(2026, 12, 8, tzinfo=UTC))


def test_end_to_end_ingest(make_vision_client: MakeClient, tmp_path: Path) -> None:
    report = ingest_klines(
        make_vision_client(),
        CLOCK,
        symbol="btcusdt",
        interval=BarInterval.H1,
        start=date(2024, 12, 1),
        end=date(2025, 2, 1),
        root=tmp_path,
    )
    assert report.files_downloaded == 2
    # 2025-02 monthly is not in the fixtures, so the daily fallback is tried for each day
    assert "2025-02-01" in report.missing
    assert report.months_from_daily == []
    assert report.rows_written == 48

    bars = load_bars("BINANCE:BTCUSDT", BarInterval.H1, tmp_path)
    summary = summarize_bars(bars, BarInterval.H1)
    assert summary.rows == 48
    # fixtures hold only the first 24h of each month: one gap from 2024-12-02 to 2025-01-01
    assert summary.gaps == 1
    assert summary.missing_points == 720


def test_ingest_is_idempotent(make_vision_client: MakeClient, tmp_path: Path) -> None:
    kwargs = {
        "symbol": "BTCUSDT",
        "interval": BarInterval.H1,
        "start": date(2025, 1, 1),
        "end": date(2025, 1, 1),
        "root": tmp_path,
    }
    ingest_klines(make_vision_client(), CLOCK, **kwargs)  # type: ignore[arg-type]
    again = ingest_klines(make_vision_client(), CLOCK, **kwargs)  # type: ignore[arg-type]
    assert again.files_already_present == 1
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
    assert "Linhas normalizadas: 24" in result.output
    summary = runner.invoke(cli.app, ["data", "summary", "BTCUSDT"])
    assert summary.exit_code == 0, summary.output
    assert "Linhas: 24" in summary.output
    assert "Lacunas: 0" in summary.output


def test_cli_rejects_bad_month() -> None:
    result = CliRunner().invoke(
        cli.app, ["data", "download", "BTCUSDT", "--start", "jan", "--end", "2025-01"]
    )
    assert result.exit_code != 0


def test_current_month_uses_daily_archives(make_vision_client: MakeClient, tmp_path: Path) -> None:
    clock = SimulatedClock(datetime(2026, 12, 8, 3, tzinfo=UTC))
    report = ingest_klines(
        make_vision_client(),
        clock,
        symbol="BTCUSDT",
        interval=BarInterval.H1,
        start=date(2026, 12, 1),
        end=date(2026, 12, 1),
        root=tmp_path,
    )
    assert report.months_from_daily == ["2026-12"]
    assert report.files_downloaded == 1  # only 2026-12-05 exists in the fixtures
    assert len(report.missing) == 6  # 2026-12-01..04, 06, 07 (until yesterday)
    bars = load_bars("BINANCE:BTCUSDT", BarInterval.H1, tmp_path)
    assert bars.height == 24
    assert bars.item(0, "open_time") == datetime(2026, 12, 5, tzinfo=UTC)


def test_never_requests_future_files(make_vision_client: MakeClient, tmp_path: Path) -> None:
    clock = SimulatedClock(datetime(2026, 12, 8, 3, tzinfo=UTC))
    report = ingest_klines(
        make_vision_client(),
        clock,
        symbol="BTCUSDT",
        interval=BarInterval.H1,
        start=date(2027, 1, 1),
        end=date(2027, 3, 1),
        root=tmp_path,
    )
    assert report.files_requested == 0


def test_funding_and_metrics_ingest(make_vision_client: MakeClient, tmp_path: Path) -> None:
    funding = ingest_funding(
        make_vision_client(),
        CLOCK,
        symbol="BTCUSDT",
        start=date(2026, 10, 1),
        end=date(2026, 10, 1),
        root=tmp_path,
    )
    assert funding.rows_written == 93
    assert summarize_funding(load_funding("BTCUSDT", tmp_path)).gaps == 0

    metrics = ingest_metrics(
        make_vision_client(),
        CLOCK,
        symbol="BTCUSDT",
        start=date(2026, 12, 1),
        end=date(2026, 12, 1),
        root=tmp_path,
    )
    assert metrics.files_downloaded == 2  # 12-01 and 12-02 exist in the fixtures
    assert metrics.rows_written == 576
    summary = summarize_metrics(load_metrics("BTCUSDT", tmp_path))
    assert summary.rows == 576
    assert summary.gaps == 0
