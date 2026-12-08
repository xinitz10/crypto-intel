from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from crypto_intel.core.market import BarInterval
from crypto_intel.data.normalize.klines import (
    BAR_SCHEMA,
    BarValidationError,
    find_gaps,
    normalize_klines,
    read_kline_zip,
    validate_bars,
)

INGEST = datetime(2026, 12, 8, tzinfo=UTC)


def _bars(path: Path) -> pl.DataFrame:
    return normalize_klines(
        read_kline_zip(path),
        source="binance_vision",
        instrument_id="BINANCE:BTCUSDT",
        interval=BarInterval.H1,
        ingest_time=INGEST,
    )


@pytest.mark.parametrize(
    ("name", "first_open"),
    [
        ("BTCUSDT-1h-2024-12.zip", datetime(2024, 12, 1, tzinfo=UTC)),  # millisecond timestamps
        ("BTCUSDT-1h-2025-01.zip", datetime(2025, 1, 1, tzinfo=UTC)),  # microsecond timestamps
    ],
)
def test_both_timestamp_units_normalize_identically(
    vision_fixtures: Path, name: str, first_open: datetime
) -> None:
    bars = _bars(vision_fixtures / name)
    assert dict(bars.schema) == BAR_SCHEMA
    assert bars.height == 24
    assert bars.item(0, "open_time") == first_open
    assert bars.item(23, "open_time") == first_open + timedelta(hours=23)


def test_point_in_time_columns(vision_fixtures: Path) -> None:
    bars = _bars(vision_fixtures / "BTCUSDT-1h-2025-01.zip")
    first = bars.row(0, named=True)
    assert first["event_time"] == first["open_time"] + timedelta(hours=1)
    assert first["available_time"] == first["event_time"] + timedelta(seconds=2)
    assert (bars["available_time"] > bars["open_time"]).all()
    assert (bars["ingest_time"] == INGEST).all()


def test_real_values_preserved(vision_fixtures: Path) -> None:
    first = _bars(vision_fixtures / "BTCUSDT-1h-2025-01.zip").row(0, named=True)
    assert first["open"] == 93576.0
    assert first["close"] == 94401.14
    assert first["trades"] == 93525


def test_duplicates_rejected(vision_fixtures: Path) -> None:
    bars = _bars(vision_fixtures / "BTCUSDT-1h-2025-01.zip")
    with pytest.raises(BarValidationError, match="duplicate"):
        validate_bars(pl.concat([bars, bars.head(1)]), BarInterval.H1)


def _normalize(raw: pl.DataFrame) -> pl.DataFrame:
    return normalize_klines(
        raw,
        source="binance_vision",
        instrument_id="BINANCE:BTCUSDT",
        interval=BarInterval.H1,
        ingest_time=INGEST,
    )


def test_exact_duplicate_rows_are_dropped(vision_fixtures: Path) -> None:
    # real case: AXSUSDT-1d-2026-02 repeats one row byte-for-byte
    raw = read_kline_zip(vision_fixtures / "BTCUSDT-1h-2025-01.zip")
    bars = _normalize(pl.concat([raw.head(1), raw]))
    assert bars.height == 24


def test_conflicting_duplicate_rows_still_fail(vision_fixtures: Path) -> None:
    raw = read_kline_zip(vision_fixtures / "BTCUSDT-1h-2025-01.zip")
    conflicting = raw.head(1).with_columns(pl.col("close") + 1)
    with pytest.raises(BarValidationError, match="duplicate"):
        _normalize(pl.concat([conflicting, raw]))


def test_inconsistent_ohlc_rejected(vision_fixtures: Path) -> None:
    bars = _bars(vision_fixtures / "BTCUSDT-1h-2025-01.zip")
    broken = bars.with_columns(pl.col("high") * 0.5)
    with pytest.raises(BarValidationError, match="OHLCV"):
        validate_bars(broken, BarInterval.H1)


def test_gap_detection(vision_fixtures: Path) -> None:
    bars = _bars(vision_fixtures / "BTCUSDT-1h-2025-01.zip")
    holed = bars.filter(pl.col("open_time") != datetime(2025, 1, 1, 5, tzinfo=UTC))
    gaps = find_gaps(holed, BarInterval.H1)
    assert gaps.height == 1
    assert gaps.item(0, "gap_start") == datetime(2025, 1, 1, 5, tzinfo=UTC)
    assert gaps.item(0, "missing_bars") == 1
    assert find_gaps(bars, BarInterval.H1).is_empty()
