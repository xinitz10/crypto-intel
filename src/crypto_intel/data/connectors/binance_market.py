"""Public Binance spot market-data REST client (no API key, no orders).

Base URL ``https://data-api.binance.vision`` serves only public market data, including
``exchangeInfo``, ``depth`` and ``ticker/bookTicker`` (verified 2026-12-08 at
https://developers.binance.com/docs/binance-spot-api-docs/faqs/market_data_only).

Request weights (verified 2026-12-08, spot REST docs): exchangeInfo 20; depth 5 for
limit 1-100; bookTicker 2 (one symbol) or 4 (all). The IP limit is 6000 weight/minute
(``rateLimits`` in exchangeInfo). HTTP 429 means "slow down" (honour ``Retry-After``);
HTTP 418 means the IP is banned: stop immediately (fail closed).
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://data-api.binance.vision"
BASE_URL_ENV = "CI_BINANCE_API_URL"
DEPTH_LIMIT = 100  # weight 5
TOO_MANY_REQUESTS = 429
IP_BANNED = 418
SERVER_ERROR = 500


class BinanceBannedError(RuntimeError):
    """HTTP 418: the IP was banned for ignoring rate limits. Never retry automatically."""


class BinanceMarketClient:
    def __init__(
        self,
        client: httpx.Client | None = None,
        base_url: str | None = None,
        max_retries: int = 4,
        backoff_seconds: float = 1.0,
    ) -> None:
        self._client = client or httpx.Client(timeout=30.0)
        self._base_url = (base_url or os.environ.get(BASE_URL_ENV, DEFAULT_BASE_URL)).rstrip("/")
        self._max_retries = max_retries
        self._backoff = backoff_seconds

    def _get(self, path: str, params: dict[str, str] | None = None) -> bytes:
        url = f"{self._base_url}{path}"
        for attempt in range(self._max_retries + 1):
            wait = self._backoff * (2**attempt)
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError:
                if attempt == self._max_retries:
                    raise
            else:
                if response.status_code == IP_BANNED:
                    raise BinanceBannedError(f"HTTP 418 from {url}: IP banned, stopping")
                if response.status_code == TOO_MANY_REQUESTS:
                    wait = max(wait, float(response.headers.get("Retry-After", "60")))
                elif response.status_code < SERVER_ERROR:
                    response.raise_for_status()
                    return response.content
                if attempt == self._max_retries:
                    response.raise_for_status()
            time.sleep(wait)
        raise RuntimeError("unreachable")  # pragma: no cover

    def exchange_info_raw(self, symbols: list[str] | None = None) -> bytes:
        """Raw exchangeInfo JSON for ``symbols`` (all symbols when None)."""
        params = {"symbols": json.dumps(symbols, separators=(",", ":"))} if symbols else None
        return self._get("/api/v3/exchangeInfo", params)

    def klines_raw(
        self, symbol: str, interval: str, start_ms: int, end_ms: int, limit: int = 1000
    ) -> bytes:
        """Klines in [start_ms, end_ms] (weight 2, up to 1000 rows). The answer can include
        the candle still in progress: callers must drop candles that have not closed."""
        params = {
            "symbol": symbol,
            "interval": interval,
            "startTime": str(start_ms),
            "endTime": str(end_ms),
            "limit": str(limit),
        }
        return self._get("/api/v3/klines", params)

    def book_ticker_raw(self, symbol: str) -> bytes:
        """Best bid and ask now (weight 2): ``{"symbol", "bidPrice", "bidQty", "askPrice",
        "askQty"}``."""
        return self._get("/api/v3/ticker/bookTicker", {"symbol": symbol})

    def depth_raw(self, symbol: str, limit: int = DEPTH_LIMIT) -> bytes:
        return self._get("/api/v3/depth", {"symbol": symbol, "limit": str(limit)})

    def depth(self, symbol: str, limit: int = DEPTH_LIMIT) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.depth_raw(symbol, limit))
        return data
