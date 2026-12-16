"""Total stablecoin supply from DefiLlama's free API (public, no key, no orders).

Verified 2026-12-16 at https://api-docs.defillama.com/ (and its ``llms-free.txt``): the free
host ``https://stablecoins.llama.fi`` needs no key; ``GET /stablecoincharts/all`` returns the
"historical mcap sum of all stablecoins" as a list of
``{"date": "<unix seconds, 00:00 UTC>", "totalCirculating": {...},
"totalCirculatingUSD": {"peggedUSD": ..., "peggedEUR": ..., ...}}``, oldest first, one point
per day; the newest point is the current (unfinished) day. On the free hosts a 429 is the
free rate limit and a 402 means the endpoint is only on the paid plan: we never use the paid
host (``pro-api.llama.fi``), so a 402 is an error, not something to retry.
"""

from __future__ import annotations

import os
import time

import httpx

DEFAULT_URL = "https://stablecoins.llama.fi"
URL_ENV = "CI_DEFILLAMA_STABLECOINS_URL"
ATTRIBUTION = "Fonte: DefiLlama (stablecoins.llama.fi), dados abertos"
SERVER_ERROR = 500
TOO_MANY_REQUESTS = 429


class DefiLlamaClient:
    def __init__(
        self,
        client: httpx.Client | None = None,
        base_url: str | None = None,
        max_retries: int = 4,
        backoff_seconds: float = 2.0,
    ) -> None:
        self._client = client or httpx.Client(timeout=60.0)
        self._base_url = (base_url or os.environ.get(URL_ENV, DEFAULT_URL)).rstrip("/")
        self._max_retries = max_retries
        self._backoff = backoff_seconds

    def stablecoin_supply_raw(self) -> bytes:
        """Daily total supply of all stablecoins (whole history) as the raw JSON answer."""
        url = f"{self._base_url}/stablecoincharts/all"
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.get(url)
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
