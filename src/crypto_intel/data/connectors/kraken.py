"""USDT price in US dollars from Kraken's public API (no key, no account, no orders).

Verified 2026-12-16 at https://docs.kraken.com/api-reference/market-data/get-ticker-information
and with a live call: ``GET https://api.kraken.com/0/public/Ticker?pair=USDTUSD`` answers
``{"error": [], "result": {"USDTZUSD": {"a": [ask, ...], "b": [bid, ...], ...}}}`` (the key is
Kraken's internal pair name, not the one asked for). The answer has no timestamp. Public calls
are limited per IP; one per second or less stays within the limit.

Use decided by Fellipe on 2026-12-16 (docs/DECISIONS_LOG.md #20): personal, non-commercial, one
call per manual check and **no retries**, because Kraken's terms restrict automation.
"""

from __future__ import annotations

import os

import httpx

DEFAULT_URL = "https://api.kraken.com"
URL_ENV = "CI_KRAKEN_API_URL"


class KrakenClient:
    def __init__(self, client: httpx.Client | None = None, base_url: str | None = None) -> None:
        self._client = client or httpx.Client(timeout=15.0)
        self._base_url = (base_url or os.environ.get(URL_ENV, DEFAULT_URL)).rstrip("/")

    def ticker_raw(self, pair: str) -> bytes:
        """Current ticker of ``pair`` (e.g. ``USDTUSD``) as the raw JSON answer; one call only."""
        response = self._client.get(f"{self._base_url}/0/public/Ticker", params={"pair": pair})
        response.raise_for_status()
        return response.content
