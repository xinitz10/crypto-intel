"""Stablecoin supply: documented request, closed days only, fail closed, never shrink."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.data.connectors.defillama import DefiLlamaClient
from crypto_intel.data.ingest.liquidity import (
    StablecoinShrankError,
    ingest_stablecoin_supply,
    load_stablecoin_supply,
)
from crypto_intel.data.normalize.liquidity import (
    StablecoinFormatError,
    normalize_stablecoin_supply,
)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "defillama" / "stablecoincharts_all_sample.json"
NOW = datetime(2026, 12, 16, 15, tzinfo=UTC)  # 16/12 is still in progress


def client(
    payload: bytes, seen: list[httpx.Request] | None = None, status: int = 200
) -> DefiLlamaClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, content=payload)

    return DefiLlamaClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        base_url="https://stablecoins.example.test",
        max_retries=1,
        backoff_seconds=0.0,
    )


def test_asks_the_free_host_documented_path() -> None:
    seen: list[httpx.Request] = []
    assert client(FIXTURE.read_bytes(), seen).stablecoin_supply_raw() == FIXTURE.read_bytes()
    assert seen[0].url.path == "/stablecoincharts/all"
    assert "x-api-key" not in seen[0].headers


def test_paid_only_answer_is_an_error_not_a_retry() -> None:
    seen: list[httpx.Request] = []
    with pytest.raises(httpx.HTTPStatusError):
        client(b"{}", seen, status=402).stablecoin_supply_raw()
    assert len(seen) == 1


def test_rate_limit_is_retried_then_fails() -> None:
    seen: list[httpx.Request] = []
    with pytest.raises(httpx.HTTPStatusError):
        client(b"{}", seen, status=429).stablecoin_supply_raw()
    assert len(seen) == 2


def test_only_closed_days_and_known_at_the_end_of_the_day() -> None:
    df = normalize_stablecoin_supply(FIXTURE.read_bytes(), ingest_time=NOW)
    assert df["usd_pegged"].to_list() == [279_500_000_000.25, 280_400_000_000.0]
    first = df.row(0, named=True)
    assert first["event_time"] == datetime(2026, 12, 14, tzinfo=UTC)
    assert first["available_time"] - first["event_time"] == timedelta(days=1)
    assert df["available_time"].max() <= NOW  # type: ignore[operator]


def test_the_day_counts_once_it_is_over() -> None:
    df = normalize_stablecoin_supply(
        FIXTURE.read_bytes(), ingest_time=datetime(2026, 12, 17, tzinfo=UTC)
    )
    assert df.height == 3


def row(date: int, value: object) -> dict[str, object]:
    return {"date": str(date), "totalCirculatingUSD": {"peggedUSD": value}}


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b'{"error": "rate limited"}',
        json.dumps([{"date": "1797206400"}]).encode(),
        json.dumps([row(1797206400, "x")]).encode(),
        json.dumps([row(1797206400, -1)]).encode(),
        json.dumps([row(1797206400, float("nan"))]).encode(),
        json.dumps([row(1797206401, 1.0)]).encode(),
        json.dumps([row(1797206400, 1.0), row(1797206400, 2.0)]).encode(),
    ],
)
def test_fails_closed_on_anything_unexpected(payload: bytes) -> None:
    with pytest.raises(StablecoinFormatError):
        normalize_stablecoin_supply(payload, ingest_time=NOW)


def test_ingest_keeps_the_raw_answer_and_writes_the_table(tmp_path: Path) -> None:
    report = ingest_stablecoin_supply(client(FIXTURE.read_bytes()), SimulatedClock(NOW), tmp_path)
    assert (report.rows, report.first, report.last, report.gaps) == (
        2,
        "2026-12-14",
        "2026-12-15",
        0,
    )
    assert report.last_value == 280_400_000_000.0
    assert report.revised == 0
    assert report.raw_file.read_bytes() == FIXTURE.read_bytes()
    assert load_stablecoin_supply(tmp_path).height == 2


def test_counts_days_the_source_rewrote(tmp_path: Path) -> None:
    ingest_stablecoin_supply(client(FIXTURE.read_bytes()), SimulatedClock(NOW), tmp_path)
    rewritten = json.dumps([row(1797206400, 1.0), row(1797292800, 280_400_000_000.0)]).encode()
    later = NOW + timedelta(hours=1)
    report = ingest_stablecoin_supply(client(rewritten), SimulatedClock(later), tmp_path)
    assert report.revised == 1


def test_never_shrinks_what_is_stored(tmp_path: Path) -> None:
    ingest_stablecoin_supply(client(FIXTURE.read_bytes()), SimulatedClock(NOW), tmp_path)
    shorter = json.dumps([row(1797292800, 1.0)]).encode()
    with pytest.raises(StablecoinShrankError):
        ingest_stablecoin_supply(
            client(shorter), SimulatedClock(NOW + timedelta(hours=1)), tmp_path
        )
    assert load_stablecoin_supply(tmp_path).height == 2


def test_bad_answer_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(StablecoinFormatError):
        ingest_stablecoin_supply(client(b"[1]"), SimulatedClock(NOW), tmp_path)
    assert not (tmp_path / "raw").exists()
    assert load_stablecoin_supply(tmp_path).is_empty()
