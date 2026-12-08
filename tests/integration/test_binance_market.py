"""Live-snapshot ingestion against a fake Binance market-data API (no network)."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.data.connectors.binance_market import BinanceBannedError, BinanceMarketClient
from crypto_intel.data.ingest.binance_market import (
    latest_symbol_rules,
    median_liquidity,
    snapshot_liquidity,
    snapshot_symbol_rules,
)
from crypto_intel.data.ingest.universe import save_universe
from crypto_intel.interfaces import cli

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "binance_api"
CLOCK = SimulatedClock(datetime(2026, 12, 8, 6, 0, tzinfo=UTC))


def btc_book(levels: int) -> dict[str, object]:
    """Thin synthetic BTC book: 0.001 BTC per 1-dollar level around 90,000."""
    bids = [[f"{90000 - i}.00", "0.001"] for i in range(levels)]
    asks = [[f"{90001 + i}.00", "0.001"] for i in range(levels)]
    return {"lastUpdateId": 1, "bids": bids, "asks": asks}


def fake_api(calls: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.url.path}?{request.url.query.decode()}")
        if request.url.path == "/api/v3/exchangeInfo":
            return httpx.Response(
                200, content=(FIXTURES / "exchange_info_btc_pepe.json").read_bytes()
            )
        if request.url.path == "/api/v3/depth":
            symbol = request.url.params["symbol"]
            if symbol == "PEPEUSDT":
                return httpx.Response(
                    200, content=(FIXTURES / "depth_pepeusdt_trimmed.json").read_bytes()
                )
            if symbol == "BTCUSDT":
                return httpx.Response(200, json=btc_book(int(request.url.params["limit"])))
            return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def client(calls: list[str]) -> BinanceMarketClient:
    return BinanceMarketClient(
        client=httpx.Client(transport=fake_api(calls)),
        base_url="https://api.test",
        backoff_seconds=0,
    )


def test_symbol_rules_snapshot_is_stored(tmp_path: Path) -> None:
    rules = snapshot_symbol_rules(client([]), CLOCK, tmp_path)
    assert {r.symbol for r in rules} == {"BTCUSDT", "PEPEUSDT"}
    raw = list((tmp_path / "raw" / "binance_api" / "exchange_info").rglob("*.json"))
    assert len(raw) == 1
    table = pl.read_parquet(next((tmp_path / "normalized" / "symbol_rules").glob("*.parquet")))
    assert table["min_notional"].to_list() == ["5.00000000", "1.00000000"]  # exact text
    assert (table["available_time"] == CLOCK.now()).all()
    assert latest_symbol_rules(tmp_path)["BTCUSDT"].min_notional == Decimal(5)


def test_liquidity_asks_for_more_levels_only_when_needed(tmp_path: Path) -> None:
    calls: list[str] = []
    results = snapshot_liquidity(
        client(calls), CLOCK, ["PEPEUSDT", "BTCUSDT"], min_depth_usdt=Decimal(50_000), root=tmp_path
    )
    pepe, btc = results["PEPEUSDT"].snapshot, results["BTCUSDT"].snapshot
    assert pepe is not None and btc is not None
    depth_calls = [c for c in calls if "depth" in c]
    # PEPE: the ±1% band fits in 100 levels -> one request. BTC: 100 levels cover only
    # 100 of the ~900 dollars of the ±1% band and hold ~9,000 USDT (< 50,000), so it asks
    # for 1000 levels, which cover the whole band
    assert sum("PEPEUSDT" in c for c in depth_calls) == 1
    btc_limits = [c.rsplit("limit=", 1)[1] for c in depth_calls if "BTCUSDT" in c]
    assert btc_limits == ["100", "1000"]
    assert not btc.truncated
    assert len(list((tmp_path / "normalized" / "liquidity").glob("*.parquet"))) == 1


def test_unknown_symbol_is_reported_not_raised(tmp_path: Path) -> None:
    results = snapshot_liquidity(
        client([]), CLOCK, ["NOPEUSDT"], min_depth_usdt=Decimal(1), root=tmp_path
    )
    # HTTP 400 is a client error: it surfaces as an error for that symbol only
    assert results["NOPEUSDT"].snapshot is None
    assert results["NOPEUSDT"].error


def test_banned_ip_stops_immediately() -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(418))
    banned = BinanceMarketClient(
        client=httpx.Client(transport=transport), base_url="https://api.test"
    )
    with pytest.raises(BinanceBannedError):
        banned.depth_raw("BTCUSDT")


def test_rate_limit_waits_and_retries() -> None:
    answers = [httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(200, json={})]
    transport = httpx.MockTransport(lambda _: answers.pop(0))
    slow = BinanceMarketClient(
        client=httpx.Client(transport=transport), base_url="https://api.test", backoff_seconds=0
    )
    assert json.loads(slow.depth_raw("BTCUSDT")) == {}


def test_cli_universe_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    month = datetime(2026, 12, 1, tzinfo=UTC)
    history = pl.DataFrame(
        {
            "rebalance_time": [month, month],
            "available_time": [month, month],
            "rank": [1, 2],
            "instrument_id": ["BINANCE:BTCUSDT", "BINANCE:PEPEUSDT"],
            "adv_usdt": [1.2e9, 4e7],
            "history_days": [1644, 1306],
        },
        schema={
            "rebalance_time": pl.Datetime("us", "UTC"),
            "available_time": pl.Datetime("us", "UTC"),
            "rank": pl.Int64(),
            "instrument_id": pl.String(),
            "adv_usdt": pl.Float64(),
            "history_days": pl.Int64(),
        },
    )
    save_universe(history, [], tmp_path)

    def fake_client() -> BinanceMarketClient:
        return client([])

    monkeypatch.setattr(cli, "BinanceMarketClient", fake_client)
    result = CliRunner().invoke(cli.app, ["universe", "check", "--samples", "3", "--pause", "0"])
    # PEPE's one-tick spread (~27.9 bps) is above the 10 bps limit -> exit code 2
    assert result.exit_code == 2, result.output
    assert "Universo de 2026-12 conferido ao vivo (2 pares" in result.output
    assert "BTCUSDT" in result.output
    assert "REPROVADO: spread 27.9 bps > 10" in result.output
    assert "Aprovados: 1 de 2" in result.output
    assert "0.11 bps" in result.output  # 1 dollar on ~90,000


def test_median_of_samples_ignores_one_bad_reading(tmp_path: Path) -> None:
    wide = {"bids": [["99.00", "1000"]], "asks": [["101.00", "1000"]]}  # 200 bps once
    tight = {"bids": [["99.99", "1000"]], "asks": [["100.01", "1000"]]}  # 2 bps
    books = [wide, tight, tight]

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=books.pop(0))

    sampler = BinanceMarketClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)), base_url="https://api.test"
    )
    result = median_liquidity(
        sampler,
        CLOCK,
        ["XUSDT"],
        min_depth_usdt=Decimal(0),
        samples=3,
        pause_seconds=0,
        root=tmp_path,
    )
    snap = result["XUSDT"].snapshot
    assert snap is not None
    assert round(snap.spread_bps) == 2
