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

Contract names: some coins trade on futures in packs, with the pack size in front of the
name. In ``/fapi/v1/exchangeInfo`` (read 2026-12-15) the contract for spot ``PEPEUSDT`` is
``1000PEPEUSDT`` with ``baseAsset`` ``1000PEPE``; the same holds for SHIB, BONK, FLOKI and
others, and there are ``1000000`` (MOG, BOB) and ``1M`` (BABYDOGE) packs. Names that merely
start with a digit (``1INCH``, ``0G``, ``2Z``) are coins, so the mapping never guesses from a
pattern: it tries the exact spot name first, then each known pack prefix on the spot base.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from crypto_intel.data.connectors.binance_market import BinanceMarketClient

DEFAULT_FAPI_URL = "https://fapi.binance.com"
FAPI_URL_ENV = "CI_BINANCE_FAPI_URL"
PERIOD = "5m"
QUOTE = "USDT"
# pack prefixes seen in the futures contract names, in the order they are tried
PACK_PREFIXES: tuple[tuple[str, Decimal], ...] = (
    ("", Decimal(1)),
    ("1000", Decimal(1000)),
    ("1000000", Decimal(1_000_000)),
    ("1M", Decimal(1_000_000)),
)


@dataclass(frozen=True)
class PerpContract:
    """The USDT perpetual that follows a spot pair. ``multiplier`` coins per contract unit:
    prices of ``1000PEPEUSDT`` are for 1000 PEPE, quantities are in packs of 1000 PEPE."""

    spot: str
    symbol: str
    multiplier: Decimal


def match_perpetuals(spot_symbols: list[str], available: set[str]) -> dict[str, PerpContract]:
    """Spot pair -> its USDT perpetual, for the pairs that have one (exact names only)."""
    out: dict[str, PerpContract] = {}
    for spot in spot_symbols:
        if not spot.endswith(QUOTE) or spot == QUOTE:
            continue
        base = spot[: -len(QUOTE)]
        for prefix, multiplier in PACK_PREFIXES:
            candidate = f"{prefix}{base}{QUOTE}"
            if candidate in available:
                out[spot] = PerpContract(spot, candidate, multiplier)
                break
    return out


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

    def perpetuals_for(self, spot_symbols: list[str]) -> dict[str, PerpContract]:
        """The USDT perpetual of each spot pair that has one (``PEPEUSDT`` -> ``1000PEPEUSDT``)."""
        return match_perpetuals(spot_symbols, self.perpetual_symbols())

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
