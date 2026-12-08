from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl

from crypto_intel.data.normalize.derivatives import (
    FUNDING_SCHEMA,
    METRICS_SCHEMA,
    find_time_gaps,
    normalize_funding,
    normalize_metrics,
)

INGEST = datetime(2026, 12, 8, tzinfo=UTC)
KW = {"source": "binance_vision", "instrument_id": "BINANCE-USDM:BTCUSDT", "ingest_time": INGEST}


def test_funding_real_archive(vision_fixtures: Path) -> None:
    df = normalize_funding(vision_fixtures / "BTCUSDT-fundingRate-2026-10.zip", **KW)  # type: ignore[arg-type]
    assert dict(df.schema) == FUNDING_SCHEMA
    assert df.height == 93  # 31 days x 3 settlements (8h)
    first = df.row(0, named=True)
    # calc_time 1790812800001 ms = 2026-10-01 00:00:00.001 UTC
    assert first["event_time"] == datetime(2026, 10, 1, 0, 0, 0, 1000, tzinfo=UTC)
    assert first["funding_rate"] == 0.00007981
    assert first["available_time"] == first["event_time"] + timedelta(seconds=2)
    assert (df["funding_interval_hours"] == 8).all()
    assert find_time_gaps(df, timedelta(hours=8)).is_empty()


def test_metrics_real_archive_is_sorted_and_complete(vision_fixtures: Path) -> None:
    df = normalize_metrics(vision_fixtures / "BTCUSDT-metrics-2026-12-01.zip", **KW)  # type: ignore[arg-type]
    assert dict(df.schema) == METRICS_SCHEMA
    assert df.height == 288  # a full day of 5-minute windows
    assert df["event_time"].is_sorted()  # the raw file is NOT in time order
    assert df.item(0, "event_time") == datetime(2026, 12, 1, tzinfo=UTC)
    assert find_time_gaps(df, timedelta(minutes=5)).is_empty()


def test_metrics_point_in_time(vision_fixtures: Path) -> None:
    df = normalize_metrics(vision_fixtures / "BTCUSDT-metrics-2026-12-01.zip", **KW)  # type: ignore[arg-type]
    first = df.row(0, named=True)
    assert first["available_time"] == first["event_time"] + timedelta(minutes=5, seconds=2)
    assert first["open_interest"] == 105980.044
    assert (df["open_interest"] > 0).all()


def test_time_gaps_detected(vision_fixtures: Path) -> None:
    df = normalize_metrics(vision_fixtures / "BTCUSDT-metrics-2026-12-01.zip", **KW)  # type: ignore[arg-type]
    holed = df.filter(
        ~pl.col("event_time").is_between(
            datetime(2026, 12, 1, 1, tzinfo=UTC), datetime(2026, 12, 1, 1, 55, tzinfo=UTC)
        )
    )
    gaps = find_time_gaps(holed, timedelta(minutes=5))
    assert gaps.height == 1
    assert gaps.item(0, "missing_points") == 12


def test_empty_fields_become_null_not_zero(tmp_path: Path) -> None:
    import zipfile

    header = (
        "create_time,symbol,sum_open_interest,sum_open_interest_value,"
        "count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
        "count_long_short_ratio,sum_taker_long_short_vol_ratio\n"
    )
    rows = (
        '2023-08-09 02:35:00,BTCUSDT,0E-8,0E-8,"","","",0.84460617\n'
        "2023-08-01 00:00:00,BTCUSDT,1.0,2.0,1.1,1.2,,0.9\n"
        "2023-08-01 00:05:00,BTCUSDT,1.0,2.0,1.1,1.2,1.3,0.9\n"
    )
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("x.csv", header + rows)
    df = normalize_metrics(path, **KW)  # type: ignore[arg-type]
    assert df.height == 3
    assert df["global_account_ls_ratio"].null_count() == 2
    assert df["open_interest"].null_count() == 1  # 0E-8 is a bad record, not zero
    assert df["top_trader_account_ls_ratio"].null_count() == 1
