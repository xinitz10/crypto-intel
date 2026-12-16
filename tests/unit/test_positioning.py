"""Futures positioning: download plan, as-of lookups by available_time, staleness, packs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from crypto_intel.backtest.positioning import StoredPositioning, perp_candidates
from crypto_intel.core.market import instrument_id
from crypto_intel.data.connectors.binance_vision_listing import Listing
from crypto_intel.data.ingest.binance_vision import USDM_EXCHANGE, normalized_dataset_dir
from crypto_intel.data.ingest.positioning import (
    FUNDING_LISTING,
    METRICS_LISTING,
    listed_perpetuals,
    positioning_plan,
)

T0 = datetime(2024, 1, 1, tzinfo=UTC)
LAG = timedelta(minutes=5, seconds=2)


def write(
    root: Path,
    dataset: str,
    symbol: str,
    column: str,
    rows: Sequence[tuple[datetime, float | None]],
) -> None:
    folder = normalized_dataset_dir(root, dataset, instrument_id(USDM_EXCHANGE, symbol))
    folder.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "event_time": [t for t, _ in rows],
            "available_time": [t + LAG for t, _ in rows],
            column: [v for _, v in rows],
        },
        schema={
            "event_time": pl.Datetime("us", "UTC"),
            "available_time": pl.Datetime("us", "UTC"),
            column: pl.Float64,
        },
    ).write_parquet(folder / "2024-01.parquet")


def test_candidates_try_the_exact_name_then_packs() -> None:
    assert perp_candidates("BINANCE:PEPEUSDT") == [
        "PEPEUSDT",
        "1000PEPEUSDT",
        "1000000PEPEUSDT",
        "1MPEPEUSDT",
    ]
    assert perp_candidates("BINANCE:BTCBRL") == []


def test_open_interest_as_of_publication(tmp_path: Path) -> None:
    rows = [(T0 + timedelta(minutes=5 * i), 100.0 + i) for i in range(12)]
    write(tmp_path, "metrics", "BTCUSDT", "open_interest", rows)
    pos = StoredPositioning(tmp_path)
    btc = "BINANCE:BTCUSDT"
    assert pos.open_interest(btc, T0) is None  # nothing published yet
    assert pos.open_interest(btc, T0 + LAG) == 100.0  # published exactly now
    assert pos.open_interest(btc, T0 + LAG + timedelta(minutes=4)) == 100.0  # not the next one
    assert pos.open_interest(btc, T0 + LAG + timedelta(minutes=5)) == 101.0
    last = T0 + timedelta(minutes=55) + LAG
    assert pos.open_interest(btc, last + timedelta(minutes=59)) == 111.0
    assert pos.open_interest(btc, last + timedelta(hours=2)) is None  # stale: a hole


def test_missing_values_are_skipped_not_guessed(tmp_path: Path) -> None:
    write(
        tmp_path,
        "metrics",
        "ETHUSDT",
        "open_interest",
        [(T0, 50.0), (T0 + timedelta(minutes=5), None)],
    )
    pos = StoredPositioning(tmp_path)
    assert pos.open_interest("BINANCE:ETHUSDT", T0 + timedelta(minutes=12)) == 50.0


def test_pack_contracts_and_funding(tmp_path: Path) -> None:
    write(tmp_path, "metrics", "1000PEPEUSDT", "open_interest", [(T0, 7.0)])
    write(tmp_path, "funding", "1000PEPEUSDT", "funding_rate", [(T0, -0.0002)])
    pos = StoredPositioning(tmp_path)
    pepe = "BINANCE:PEPEUSDT"
    assert pos.perpetual(pepe) == "1000PEPEUSDT"
    assert pos.open_interest(pepe, T0 + timedelta(minutes=30)) == 7.0
    assert pos.funding(pepe, T0 + timedelta(hours=8)) == -0.0002
    assert pos.funding(pepe, T0 + timedelta(hours=10)) is None  # older than one funding cycle
    assert pos.perpetual("BINANCE:XYZUSDT") is None
    assert pos.open_interest("BINANCE:XYZUSDT", T0) is None
    assert pos.funding("BINANCE:XYZUSDT", T0) is None


def history(rows: list[tuple[datetime, str]]) -> pl.DataFrame:
    return pl.DataFrame(
        {"rebalance_time": [t for t, _ in rows], "instrument_id": [i for _, i in rows]},
        schema={"rebalance_time": pl.Datetime("us", "UTC"), "instrument_id": pl.String},
    )


def test_plan_downloads_universe_months_and_the_month_before() -> None:
    h = history(
        [
            (datetime(2023, 1, 1, tzinfo=UTC), "BINANCE:BTCUSDT"),
            (datetime(2023, 3, 1, tzinfo=UTC), "BINANCE:BTCUSDT"),
            (datetime(2023, 3, 1, tzinfo=UTC), "BINANCE:PEPEUSDT"),
            (datetime(2023, 3, 1, tzinfo=UTC), "BINANCE:NOPERPUSDT"),
            (datetime(2025, 1, 1, tzinfo=UTC), "BINANCE:BTCUSDT"),  # after the period
        ]
    )
    plan = positioning_plan(h, {"BTCUSDT", "1000PEPEUSDT"}, date(2023, 1, 1), date(2024, 12, 1))
    assert plan == {
        "BTCUSDT": [date(2022, 12, 1), date(2023, 1, 1), date(2023, 2, 1), date(2023, 3, 1)],
        "1000PEPEUSDT": [date(2023, 2, 1), date(2023, 3, 1)],
    }


class FakeLister:
    def list(self, prefix: str) -> Listing:
        names = {
            FUNDING_LISTING: ["BTCUSDT", "ONLYFUNDINGUSDT", "ETHUSDT"],
            METRICS_LISTING: ["BTCUSDT", "ETHUSDT", "ONLYMETRICSUSDT"],
        }[prefix]
        return Listing(prefixes=[f"{prefix}{n}/" for n in names], keys=[])


def test_listed_perpetuals_need_funding_and_open_interest() -> None:
    assert listed_perpetuals(FakeLister()) == {"BTCUSDT", "ETHUSDT"}  # type: ignore[arg-type]


def test_funding_mean_over_a_window(tmp_path: Path) -> None:
    rows = [(T0 + timedelta(hours=8 * k), v) for k, v in enumerate([0.01, -0.03, -0.06, 0.09])]
    write(tmp_path, "metrics", "BTCUSDT", "open_interest", [(T0, 1.0)])
    write(tmp_path, "funding", "BTCUSDT", "funding_rate", rows)
    pos = StoredPositioning(tmp_path)
    btc = "BINANCE:BTCUSDT"
    day = timedelta(days=1)
    # at 16:30 the third value (16:00 + 5 min) is published: mean of the three so far
    at = T0 + timedelta(hours=16, minutes=30)
    assert pos.funding_mean(btc, at, day) == pytest.approx((0.01 - 0.03 - 0.06) / 3)
    # an 8-hour window holds only the newest value
    assert pos.funding_mean(btc, at, timedelta(hours=8)) == pytest.approx(-0.06)
    assert pos.funding_mean(btc, T0, day) is None  # nothing published yet
    late = T0 + timedelta(hours=24 + 10)  # newest value 10 hours old: a hole
    assert pos.funding_mean(btc, late, day) is None
    assert pos.funding_mean("BINANCE:XYZUSDT", at, day) is None
