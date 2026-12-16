"""Coin Metrics blockchain data: documented request and paging, point-in-time, fail closed."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.data.connectors.coinmetrics import METRICS, CoinMetricsClient
from crypto_intel.data.ingest.onchain import OnchainShrankError, ingest_onchain, load_onchain
from crypto_intel.data.normalize.onchain import OnchainFormatError, normalize_asset_metrics

FIXTURES = Path(__file__).parents[1] / "fixtures" / "coinmetrics"
PAGES = [(FIXTURES / f"page_{i}.json").read_bytes() for i in (0, 1)]
NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
BASE = "https://cm.example.test/v4"


def client(pages: list[bytes], seen: list[httpx.Request] | None = None) -> CoinMetricsClient:
    answers = iter(pages)

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, content=next(answers))

    return CoinMetricsClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        base_url=BASE,
        page_pause=0.0,
    )


def test_asks_documented_parameters_and_follows_pages() -> None:
    seen: list[httpx.Request] = []
    assert client(PAGES, seen).asset_metrics_pages() == PAGES
    first = dict(seen[0].url.params)
    assert seen[0].url.path == "/v4/timeseries/asset-metrics"
    assert first["assets"] == "btc,eth"
    assert first["frequency"] == "1d"
    assert first["paging_from"] == "start"
    assert first["page_size"] == "10000"
    assert first["metrics"].split(",") == list(METRICS)
    assert dict(seen[1].url.params) == {"next_page_token": "abc"}
    assert "api_key" not in str(seen[0].url)


def test_never_follows_a_next_page_on_another_host() -> None:
    evil = json.dumps({"data": [], "next_page_url": "https://evil.test/v4/x"}).encode()
    with pytest.raises(RuntimeError):
        client([evil]).asset_metrics_pages()


def test_free_tier_refusal_fails_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"type": "forbidden"}})

    cm = CoinMetricsClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)), base_url=BASE
    )
    with pytest.raises(httpx.HTTPStatusError):
        cm.asset_metrics_pages()


def test_value_counts_only_after_the_day_is_complete() -> None:
    df = normalize_asset_metrics(PAGES, METRICS, ingest_time=NOW)
    assert df.height == 7  # ETH 15/12 has no completion time yet: waits 2 days, not known
    row = df.filter(
        (df["asset"] == "btc") & (df["metric"] == "AdrActCnt") & (df["value"] == 698245)
    ).row(0, named=True)
    assert row["event_time"] == datetime(2026, 12, 14, tzinfo=UTC)
    assert row["available_time"] == datetime(2026, 12, 15, 2, 50, tzinfo=UTC)
    assert "AssetEODCompletionTime" not in df["metric"].to_list()
    assert df.filter(df["asset"] == "eth")["metric"].to_list() == ["AdrActCnt"]  # no HashRate


def test_reviewable_value_counts_from_its_own_version_time() -> None:
    df = normalize_asset_metrics(PAGES, METRICS, ingest_time=NOW)
    flow = df.filter(df["metric"] == "FlowInExNtv").sort("event_time").row(0, named=True)
    assert flow["status"] == "flash"
    assert flow["available_time"] == datetime(2026, 12, 15, 5, 0, 0, 123456, tzinfo=UTC)


def test_without_completion_time_waits_two_days() -> None:
    later = datetime(2026, 12, 17, tzinfo=UTC)
    df = normalize_asset_metrics(PAGES, METRICS, ingest_time=later)
    eth = df.filter(
        (df["asset"] == "eth") & (df["event_time"] == datetime(2026, 12, 15, tzinfo=UTC))
    )
    assert eth["available_time"].to_list() == [later]


def row(**fields: object) -> dict[str, object]:
    return {"asset": "btc", "time": "2026-12-14T00:00:00.000000000Z", **fields}


@pytest.mark.parametrize(
    "page",
    [
        b"not json",
        b'{"error": {"type": "forbidden"}}',
        json.dumps({"data": [{"time": "2026-12-14T00:00:00Z"}]}).encode(),
        json.dumps({"data": [row(AdrActCnt="x")]}).encode(),
        json.dumps({"data": [row(AdrActCnt="NaN")]}).encode(),
        json.dumps({"data": [row(time="2026-12-14T01:00:00.000000000Z", AdrActCnt="1")]}).encode(),
        json.dumps({"data": [row(AdrActCnt="1"), row(AdrActCnt="2")]}).encode(),
    ],
)
def test_fails_closed_on_anything_unexpected(page: bytes) -> None:
    with pytest.raises(OnchainFormatError):
        normalize_asset_metrics([page], METRICS, ingest_time=NOW)


def test_ingest_keeps_every_raw_page_and_writes_the_table(tmp_path: Path) -> None:
    report = ingest_onchain(client(PAGES), SimulatedClock(NOW), tmp_path)
    assert report.rows == 7
    assert [(a.asset, a.metrics, a.first, a.last) for a in report.assets] == [
        ("btc", 3, "2026-12-14", "2026-12-15"),
        ("eth", 1, "2026-12-14", "2026-12-14"),
    ]
    assert [p.read_bytes() for p in report.raw_files] == PAGES
    assert report.revised == 0
    assert load_onchain(tmp_path).height == 7


def test_counts_revised_values_and_never_shrinks(tmp_path: Path) -> None:
    ingest_onchain(client(PAGES), SimulatedClock(NOW), tmp_path)
    later = SimulatedClock(NOW + timedelta(hours=1))
    changed = PAGES[0].replace(b'"AdrActCnt":"698245"', b'"AdrActCnt":"700000"')
    assert ingest_onchain(client([changed, PAGES[1]]), later, tmp_path).revised == 1
    with pytest.raises(OnchainShrankError):
        ingest_onchain(
            client([PAGES[0].replace(b"next_page_url", b"x")]),
            SimulatedClock(NOW + timedelta(hours=2)),
            tmp_path,
        )
    assert load_onchain(tmp_path).height == 7


def test_bad_page_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(OnchainFormatError):
        ingest_onchain(client([b"[1]"]), SimulatedClock(NOW), tmp_path)
    assert not (tmp_path / "raw").exists()
