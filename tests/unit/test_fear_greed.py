"""Fear & Greed: documented request, point-in-time stamps, fail closed, never shrink."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.data.connectors.alternative_me import AlternativeMeClient
from crypto_intel.data.ingest.sentiment import (
    FearGreedShrankError,
    ingest_fear_greed,
    load_fear_greed,
)
from crypto_intel.data.normalize.sentiment import FearGreedFormatError, normalize_fear_greed

FIXTURE = Path(__file__).parents[1] / "fixtures" / "alternative_me" / "fng_sample.json"
NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)


def client(payload: bytes, seen: list[httpx.Request] | None = None) -> AlternativeMeClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, content=payload)

    return AlternativeMeClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        base_url="https://api.example.test",
    )


def test_asks_for_the_whole_history_as_documented() -> None:
    seen: list[httpx.Request] = []
    assert client(FIXTURE.read_bytes(), seen).fear_greed_raw() == FIXTURE.read_bytes()
    assert seen[0].url.path == "/fng/"
    assert dict(seen[0].url.params) == {"limit": "0", "format": "json"}


def test_values_count_only_at_the_end_of_their_day() -> None:
    df = normalize_fear_greed(FIXTURE.read_bytes(), ingest_time=NOW)
    assert df["value"].to_list() == [9, 47, 40]  # oldest first
    first = df.row(0, named=True)
    assert first["event_time"] == datetime(2019, 2, 24, 5, tzinfo=UTC)
    assert first["available_time"] - first["event_time"] == timedelta(days=1)
    assert first["classification"] == "Extreme Fear"


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b'{"data": [], "metadata": {"error": "rate limited"}}',
        b'{"data": [{"value": "140", "timestamp": "1551157200"}], "metadata": {"error": null}}',
        b'{"data": [{"value": "x", "timestamp": "1551157200"}], "metadata": {"error": null}}',
        b'{"metadata": {"error": null}}',
    ],
)
def test_out_of_format_answers_are_refused(payload: bytes) -> None:
    with pytest.raises(FearGreedFormatError):
        normalize_fear_greed(payload, ingest_time=NOW)


def test_ingest_keeps_the_raw_answer_and_never_shrinks(tmp_path: Path) -> None:
    clock = SimulatedClock(NOW)
    report = ingest_fear_greed(client(FIXTURE.read_bytes()), clock, root=tmp_path)
    assert report.rows == 3
    assert report.first == "2019-02-24" and report.last == "2019-02-26"
    assert report.gaps == 0
    assert report.raw_file.read_bytes() == FIXTURE.read_bytes()
    assert load_fear_greed(tmp_path).height == 3
    shorter = json.loads(FIXTURE.read_bytes())
    shorter["data"] = shorter["data"][:2]
    with pytest.raises(FearGreedShrankError):
        ingest_fear_greed(client(json.dumps(shorter).encode()), clock, root=tmp_path)
    assert load_fear_greed(tmp_path).height == 3  # untouched


def test_bad_answer_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(FearGreedFormatError):
        ingest_fear_greed(client(b"oops"), SimulatedClock(NOW), root=tmp_path)
    assert not (tmp_path / "normalized").exists()
    assert not (tmp_path / "raw").exists()
