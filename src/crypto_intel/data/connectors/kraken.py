"""Kraken public ticker (no key, no account, no orders): third USDT/USD price source.

Verified 2026-12-16 at https://docs.kraken.com/api-reference/market-data/get-ticker-information
and with one live call: ``GET https://api.kraken.com/0/public/Ticker?pair=USDTUSD`` answers
``{"error": [], "result": {"USDTZUSD": {"a": [ask, ...], "b": [bid, ...], "c": [last, ...],
...}}}`` (the key is Kraken's internal pair name). The answer carries no timestamp. Public
calls are limited per IP; about one per second is within the limit. We call it once per
``ci monitor usdt`` run, for personal, non-commercial use (decision of 16/12/2026).
"""

from __future__ import annotations

import os
import time

import httpx

DEFAULT_URL = "https://api.kraken.com"
URL_ENV = "CI_KRAKEN_URL"
SERVER_ERROR = 500
TOO_MANY_REQUESTS = 429


class KrakenClient:
    def __init__(
        self,
        client: httpx.Client | None = None,
        base_url: str | None = None,
        max_retries: int = 0,  # one call per check (DECISIONS_LOG #20); never insist
        backoff_seconds: float = 2.0,
    ) -> None:
        self._client = client or httpx.Client(timeout=30.0)
        self._base_url = (base_url or os.environ.get(URL_ENV, DEFAULT_URL)).rstrip("/")
        self._max_retries = max_retries
        self._backoff = backoff_seconds

    def ticker_raw(self, pair: str = "USDTUSD") -> bytes:
        url = f"{self._base_url}/0/public/Ticker"
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.get(url, params={"pair": pair})
            except httpx.TransportError:
                if attempt == self._max_retries:
                    raise
            else:
                if (
                    response.status_code < SERVER_ERROR
                    and response.status_code != TOO_MANY_REQUESTS
                ):
                    response.raise_for_status()
                    return response.content
                if attempt == self._max_retries:
                    response.raise_for_status()
            time.sleep(self._backoff * (2**attempt))
        raise RuntimeError("unreachable")  # pragma: no cover
