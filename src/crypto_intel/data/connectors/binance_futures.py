"""Public Binance USD-M futures market-data REST client (no API key, no orders).

Used only to *read* derivatives data for analysis; the project trades spot only.

Endpoints and weights (verified 2026-12-10 at developers.binance.com, USDⓈ-M futures,
market data REST): base ``https://fapi.binance.com``; ``/fapi/v1/exchangeInfo`` weight 1;
``/fapi/v1/premiumIndex`` (mark price, index price, last funding rate) weight 1 with
symbol, 10 without; ``/fapi/v1/openInterest`` weight 1; ``/futures/data/takerlongshortRatio``
and ``/futures/data/globalLongShortAccountRatio`` weight 0 (own limit on the
``/futures/data`` paths), parameters ``symbol``, ``period`` (5m...), ``limit`` (max 500),
``startTime``/``endTime``; only the last 30 days are available.
Errors 429/418 are handled exactly like the spot client (418 stops, fail closed).
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from crypto_intel.data.connectors.binance_market import BinanceMarketClient

DEFAULT_FAPI_URL = "https://fapi.binance.com"
FAPI_URL_ENV = "CI_BINANCE_FAPI_URL"
PERIOD = "5m"


class BinanceFuturesClient(BinanceMarketClient):
    def __init__(
        self,
        client: httpx.Client | None = None,
        base_url: str | None = None,
        max_retries: int = 4,
        backoff_seconds: float = 1.0,
    ) -> None:
        super().__init__(
            client=client,
            base_url=base_url or os.environ.get(FAPI_URL_ENV, DEFAULT_FAPI_URL),
            max_retries=max_retries,
            backoff_seconds=backoff_seconds,
        )

    def exchange_info_raw(self, symbols: list[str] | None = None) -> bytes:
        return self._get("/fapi/v1/exchangeInfo")

    def perpetual_symbols(self) -> set[str]:
        """USDT-margined perpetual contracts currently trading."""
        data: dict[str, Any] = json.loads(self.exchange_info_raw())
        return {
            str(s["symbol"])
            for s in data.get("symbols", [])
            if s.get("contractType") == "PERPETUAL"
            and s.get("quoteAsset") == "USDT"
            and s.get("status") == "TRADING"
        }

    def premium_index_raw(self) -> bytes:
        """Mark/index price and funding of every contract (one call, weight 10)."""
        return self._get("/fapi/v1/premiumIndex")

    def open_interest_raw(self, symbol: str) -> bytes:
        return self._get("/fapi/v1/openInterest", {"symbol": symbol})

    def _period_params(
        self, symbol: str, limit: int, start_ms: int | None, end_ms: int | None
    ) -> dict[str, str]:
        params = {"symbol": symbol, "period": PERIOD, "limit": str(limit)}
        if start_ms is not None:
            params["startTime"] = str(start_ms)
        if end_ms is not None:
            params["endTime"] = str(end_ms)
        return params

    def taker_ratio_raw(
        self,
        symbol: str,
        limit: int = 3,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> bytes:
        """Taker buy/sell volume per finished 5-minute period (max 500, last 30 days)."""
        return self._get(
            "/futures/data/takerlongshortRatio",
            self._period_params(symbol, limit, start_ms, end_ms),
        )

    def long_short_raw(
        self,
        symbol: str,
        limit: int = 3,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> bytes:
        """Long/short account ratio (all accounts) per finished 5-minute period."""
        return self._get(
            "/futures/data/globalLongShortAccountRatio",
            self._period_params(symbol, limit, start_ms, end_ms),
        )
