"""USDT depeg monitor: documented requests, two estimates, worst one decides, fail closed."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.connectors.defillama import DefiLlamaClient
from crypto_intel.data.connectors.kraken import KrakenClient
from crypto_intel.risk.depeg import (
    PegFormatError,
    PegLevel,
    PegQuote,
    assess_peg,
    book_mid,
    kraken_mid,
    llama_prices,
    quotes_from,
)

NOW = datetime(2026, 12, 16, 20, tzinfo=UTC)
LIMIT = Decimal("0.02")
# shape of the live answer seen on 16/12 (coins.llama.fi/prices/current/...)
LLAMA = {
    "coins": {
        "coingecko:tether": {
            "price": 0.9987,
            "symbol": "USDT",
            "timestamp": int(NOW.timestamp()) - 60,
            "confidence": 0.999,
        },
        "coingecko:usd-coin": {
            "price": 0.9998,
            "symbol": "USDC",
            "timestamp": int(NOW.timestamp()) - 60,
            "confidence": 0.999,
        },
    }
}
BOOK = {
    "symbol": "USDCUSDT",
    "bidPrice": "1.00010000",
    "bidQty": "1",
    "askPrice": "1.00020000",
    "askQty": "1",
}


def test_defillama_prices_use_the_free_coins_host(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=LLAMA)

    monkeypatch.setenv("CI_DEFILLAMA_COINS_URL", "https://coins.example.test")
    c = DefiLlamaClient(client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert json.loads(c.current_prices_raw(["tether", "usd-coin"])) == LLAMA
    assert seen[0].url.host == "coins.example.test"
    assert seen[0].url.path == "/prices/current/coingecko:tether,coingecko:usd-coin"
    assert "x-api-key" not in seen[0].headers


def test_binance_book_ticker_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=BOOK)

    c = BinanceMarketClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        base_url="https://binance.example.test",
    )
    assert json.loads(c.book_ticker_raw("USDCUSDT")) == BOOK
    assert seen[0].url.path == "/api/v3/ticker/bookTicker"
    assert seen[0].url.params["symbol"] == "USDCUSDT"


def test_two_estimates_from_the_answers() -> None:
    prices = llama_prices(LLAMA)
    assert prices["tether"][0] == Decimal("0.9987")
    mid = book_mid(BOOK)
    assert mid == Decimal("1.00015")
    quotes = quotes_from(prices, mid, NOW)
    assert [q.usd for q in quotes] == [Decimal("0.9987"), Decimal("0.9998") / mid]
    report = assess_peg(quotes, NOW, LIMIT)
    assert report.level is PegLevel.OK and not report.blocks_new_risk
    assert report.deviation == Decimal("0.0013")


@pytest.mark.parametrize(
    ("usd", "level"),
    [
        ("1.000", PegLevel.OK),
        ("0.990", PegLevel.OK),  # exactly half the limit is still ok
        ("0.989", PegLevel.WATCH),
        ("1.015", PegLevel.WATCH),
        ("0.980", PegLevel.WATCH),  # exactly at the limit
        ("0.979", PegLevel.BREACH),
        ("1.030", PegLevel.BREACH),  # above 1 dollar counts too
    ],
)
def test_levels(usd: str, level: PegLevel) -> None:
    report = assess_peg([PegQuote("x", Decimal(usd), NOW)], NOW, LIMIT)
    assert report.level is level
    assert report.blocks_new_risk == (level is PegLevel.BREACH)


def test_worst_fresh_estimate_decides_and_stale_ones_are_ignored() -> None:
    quotes = [
        PegQuote("bom", Decimal("0.999"), NOW),
        PegQuote("ruim", Decimal("0.970"), NOW - timedelta(minutes=5)),
        PegQuote("velho", Decimal("0.500"), NOW - timedelta(hours=2)),
    ]
    report = assess_peg(quotes, NOW, LIMIT)
    assert report.level is PegLevel.BREACH
    assert report.worst is not None and report.worst.source == "ruim"
    assert [q.source for q in report.stale] == ["velho"]


def test_no_fresh_estimate_fails_closed() -> None:
    old = [PegQuote("velho", Decimal("1.0"), NOW - timedelta(hours=1))]
    for quotes in ([], old):
        report = assess_peg(quotes, NOW, LIMIT)
        assert report.level is PegLevel.UNKNOWN and report.blocks_new_risk


def test_missing_pieces_give_fewer_estimates() -> None:
    prices = llama_prices(LLAMA)
    assert len(quotes_from(prices, None, NOW)) == 1  # Binance down: only DefiLlama
    assert len(quotes_from({"usd-coin": prices["usd-coin"]}, Decimal(1), NOW)) == 1
    assert quotes_from({}, Decimal(1), NOW) == []


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"coins": []},
        {"coins": {"coingecko:tether": {"price": None, "timestamp": 1}}},
        {"coins": {"coingecko:tether": {"price": 0, "timestamp": 1}}},
        {"coins": {"coingecko:tether": {"price": "nan", "timestamp": 1}}},
        {"coins": {"coingecko:tether": {"price": 1.0, "timestamp": "x"}}},
        {"coins": {"coingecko:tether": {"price": True, "timestamp": 1}}},
    ],
)
def test_odd_defillama_answers_are_errors(payload: object) -> None:
    with pytest.raises(PegFormatError):
        llama_prices(payload)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"bidPrice": "1"},
        {"bidPrice": "1.1", "askPrice": "1.0"},
        {"bidPrice": "x", "askPrice": "1"},
    ],
)
def test_odd_binance_answers_are_errors(payload: object) -> None:
    with pytest.raises(PegFormatError):
        book_mid(payload)


# shape of the live answer seen on 16/12 (api.kraken.com/0/public/Ticker?pair=USDTUSD)
KRAKEN: dict[str, object] = {
    "error": [],
    "result": {
        "USDTZUSD": {
            "a": ["0.99866000", "295805", "295805.000"],
            "b": ["0.99865000", "152391", "152391.000"],
            "c": ["0.99865000", "335.84200000"],
        }
    },
}


def test_kraken_request_and_mid() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=KRAKEN)

    c = KrakenClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        base_url="https://kraken.example.test",
    )
    assert kraken_mid(json.loads(c.ticker_raw("USDTUSD"))) == Decimal("0.998655")
    assert seen[0].url.path == "/0/public/Ticker"
    assert seen[0].url.params["pair"] == "USDTUSD"
    assert "API-Key" not in seen[0].headers


def test_kraken_is_a_separate_estimate_timed_by_the_call() -> None:
    quotes = quotes_from({}, None, NOW, Decimal("0.9987"))
    assert [(q.usd, q.as_of) for q in quotes] == [(Decimal("0.9987"), NOW)]


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"error": ["EGeneral:Invalid arguments"], "result": {}},
        {"error": [], "result": {}},
        {"error": [], "result": {"A": {"a": ["1"], "b": ["1"]}, "B": {"a": ["1"], "b": ["1"]}}},
        {"error": [], "result": {"A": {"a": [], "b": ["1"]}}},
        {"error": [], "result": {"A": {"a": ["0.9"], "b": ["1.0"]}}},
        {"error": [], "result": {"A": []}},
    ],
)
def test_odd_kraken_answers_are_errors(payload: object) -> None:
    with pytest.raises(PegFormatError):
        kraken_mid(payload)


def test_kraken_is_called_once_even_when_it_fails() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(429)

    c = KrakenClient(client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(httpx.HTTPStatusError):
        c.ticker_raw("USDTUSD")
    assert len(seen) == 1
