"""Crypto Fear & Greed Index from Alternative.me (public, no key, no orders).

Verified 2026-12-16 at https://alternative.me/crypto/fear-and-greed-index/ ("Fear and Greed
Index API"): ``GET https://api.alternative.me/fng/`` with ``limit`` (``0`` = all available
data), ``format`` (json) and ``date_format`` (empty = unix time). Answer:
``{"name": ..., "data": [{"value": "40", "value_classification": "Fear",
"timestamp": "1551157200", ...}], "metadata": {"error": null}}``, newest first, one value
per day. Terms on the same page: the source must be acknowledged next to the data
(``ATTRIBUTION``); the data may not be used to impersonate Alternative.me.
"""

from __future__ import annotations

import os
import time

import httpx

DEFAULT_URL = "https://api.alternative.me"
URL_ENV = "CI_ALTERNATIVE_ME_URL"
ATTRIBUTION = "Fonte: Alternative.me, Crypto Fear & Greed Index"
SERVER_ERROR = 500
TOO_MANY_REQUESTS = 429


class AlternativeMeClient:
    def __init__(
        self,
        client: httpx.Client | None = None,
        base_url: str | None = None,
        max_retries: int = 4,
        backoff_seconds: float = 1.0,
    ) -> None:
        self._client = client or httpx.Client(timeout=30.0)
        self._base_url = (base_url or os.environ.get(URL_ENV, DEFAULT_URL)).rstrip("/")
        self._max_retries = max_retries
        self._backoff = backoff_seconds

    def fear_greed_raw(self) -> bytes:
        """The whole history (``limit=0``) as the raw JSON answer."""
        url = f"{self._base_url}/fng/"
        params = {"limit": "0", "format": "json"}
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.get(url, params=params)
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
