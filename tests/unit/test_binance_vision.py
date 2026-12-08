from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest

from crypto_intel.core.market import BarInterval, MarketType
from crypto_intel.data.connectors.binance_vision import (
    ArchiveNotFoundError,
    BinanceVisionClient,
    ChecksumMismatchError,
    Dataset,
    Period,
    VisionArchive,
    days_in_month,
    kline_archive,
    months_between,
    parse_checksum,
)

DEC = kline_archive("BTCUSDT", BarInterval.H1, date(2024, 12, 1))

MakeClient = Callable[..., BinanceVisionClient]


def test_archive_paths_match_binance_layout() -> None:
    assert DEC.remote_path == "data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2024-12.zip"
    daily = kline_archive("BTCUSDT", BarInterval.H1, date(2026, 12, 5), Period.DAILY)
    assert daily.remote_path == "data/spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2026-12-05.zip"
    funding = VisionArchive(
        MarketType.USDM_FUTURES, Dataset.FUNDING_RATE, Period.MONTHLY, "BTCUSDT", date(2026, 10, 1)
    )
    assert funding.remote_path == (
        "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip"
    )
    metrics = VisionArchive(
        MarketType.USDM_FUTURES, Dataset.METRICS, Period.DAILY, "BTCUSDT", date(2026, 12, 1)
    )
    assert metrics.remote_path == (
        "data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2026-12-01.zip"
    )


def test_archive_rejects_inconsistent_definitions() -> None:
    with pytest.raises(ValueError, match="interval"):
        VisionArchive(MarketType.SPOT, Dataset.KLINES, Period.MONTHLY, "BTCUSDT", date(2024, 1, 1))
    with pytest.raises(ValueError, match="first day"):
        kline_archive("BTCUSDT", BarInterval.H1, date(2024, 1, 15))


def test_days_in_month() -> None:
    assert len(days_in_month(date(2024, 2, 1))) == 29
    assert days_in_month(date(2026, 12, 1), until=date(2026, 12, 3)) == [
        date(2026, 12, 1),
        date(2026, 12, 2),
        date(2026, 12, 3),
    ]


def test_months_between_wraps_year() -> None:
    assert months_between(date(2024, 11, 15), date(2025, 2, 1)) == [
        date(2024, 11, 1),
        date(2024, 12, 1),
        date(2025, 1, 1),
        date(2025, 2, 1),
    ]


def test_parse_checksum_rejects_wrong_filename() -> None:
    good = "a" * 64 + "  BTCUSDT-1h-2024-12.zip\n"
    assert parse_checksum(good, "BTCUSDT-1h-2024-12.zip") == "a" * 64
    with pytest.raises(ValueError, match="CHECKSUM"):
        parse_checksum(good, "ETHUSDT-1h-2024-12.zip")


def test_download_verifies_and_stores(make_vision_client: MakeClient, tmp_path: Path) -> None:
    client = make_vision_client()
    first = client.download(DEC, tmp_path)
    assert first.downloaded is True
    assert first.path.exists()
    assert (tmp_path / "raw" / "binance_vision" / "manifest.json").exists()
    offline = BinanceVisionClient(
        client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500))),
        backoff_seconds=0,
        max_retries=0,
    )
    second = offline.download(DEC, tmp_path)  # stored raw file: no network needed
    assert second.downloaded is False
    assert second.sha256 == first.sha256


def test_checksum_mismatch_stores_nothing(make_vision_client: MakeClient, tmp_path: Path) -> None:
    bad = httpx.Response(200, content=b"0" * 64 + b"  BTCUSDT-1h-2024-12.zip\n")
    client = make_vision_client({"BTCUSDT-1h-2024-12.zip.CHECKSUM": bad})
    with pytest.raises(ChecksumMismatchError):
        client.download(DEC, tmp_path)
    assert not DEC.local_path(tmp_path).exists()


def test_missing_archive_raises(make_vision_client: MakeClient, tmp_path: Path) -> None:
    missing = kline_archive("BTCUSDT", BarInterval.H1, date(2030, 1, 1))
    with pytest.raises(ArchiveNotFoundError):
        make_vision_client().download(missing, tmp_path)


def test_retries_server_errors(vision_fixtures: Path, tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(503)
        name = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, content=(vision_fixtures / name).read_bytes())

    client = BinanceVisionClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        base_url="https://data.binance.vision",
        backoff_seconds=0,
    )
    assert client.download(DEC, tmp_path).downloaded is True
    assert calls["n"] == 4  # 2 failures + zip + checksum
