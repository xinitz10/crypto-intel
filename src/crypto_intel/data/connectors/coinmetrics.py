"""Daily blockchain metrics for BTC and ETH from Coin Metrics' free Community API (no key).

Verified 2026-12-16 in Coin Metrics' official OpenAPI document (``openapi.yaml`` in
github.com/coinmetrics/api-client-python; the docs site now needs a login) and against the
live API:

- root ``https://community-api.coinmetrics.io/v4``, no key; data "available to the community
  under the Creative Commons" **BY-NC 4.0** license (non-commercial, credit the source);
- ``GET /timeseries/asset-metrics`` with ``assets``, ``metrics``, ``frequency=1d``,
  ``page_size`` (max 10000), ``paging_from`` (``start``) and ``next_page_url`` to follow;
- rate limit: 10 requests per 6 seconds per IP (we wait between pages);
- a metric outside the free tier answers 403 ``forbidden`` (we never hide it: fail closed).

Answer: ``{"data": [{"asset": "btc", "time": "2026-12-15T00:00:00.000000000Z",
"AdrActCnt": "689359", "FlowInExNtv-status": "flash", "FlowInExNtv-status-time": "...",
...}], "next_page_url": "..."}``. Values are strings (or null).
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, cast

import httpx

DEFAULT_URL = "https://community-api.coinmetrics.io/v4"
URL_ENV = "CI_COINMETRICS_URL"
ATTRIBUTION = "Fonte: Coin Metrics Community Data (licença CC BY-NC 4.0, uso não comercial)"
ASSETS = ("btc", "eth")
# Free-tier daily metrics checked on 2026-12-16 (all answered for btc and eth).
METRICS = (
    "AssetEODCompletionTime",  # when the day's data was complete (unix seconds)
    "AdrActCnt",  # active addresses
    "TxCnt",  # transactions
    "FeeTotNtv",  # total fees, in the coin
    "IssTotNtv",  # new coins issued, in the coin
    "SplyCur",  # current supply
    "CapMrktCurUSD",  # market value in USD
    "CapMVRVCur",  # market value / realized value
    "HashRate",  # mining power (BTC only; empty for ETH)
    "FlowInExNtv",  # coins sent to exchanges
    "FlowOutExNtv",  # coins withdrawn from exchanges
    "SplyExNtv",  # coins held on exchanges
)
PAGE_SIZE = 10000
SERVER_ERROR = 500
TOO_MANY_REQUESTS = 429
PAGE_PAUSE_SECONDS = 0.7  # 10 requests per 6 s: one page every 0.7 s stays under it
MAX_PAGES = 50


class CoinMetricsClient:
    def __init__(
        self,
        client: httpx.Client | None = None,
        base_url: str | None = None,
        max_retries: int = 4,
        backoff_seconds: float = 2.0,
        page_pause: float = PAGE_PAUSE_SECONDS,
    ) -> None:
        self._client = client or httpx.Client(timeout=60.0)
        self._base_url = (base_url or os.environ.get(URL_ENV, DEFAULT_URL)).rstrip("/")
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self._pause = page_pause

    def asset_metrics_pages(self) -> list[bytes]:
        """Whole daily history of ``METRICS`` for ``ASSETS``, oldest first, page by page."""
        url: str | None = f"{self._base_url}/timeseries/asset-metrics"
        params: dict[str, str] | None = {
            "assets": ",".join(ASSETS),
            "metrics": ",".join(METRICS),
            "frequency": "1d",
            "page_size": str(PAGE_SIZE),
            "paging_from": "start",
        }
        pages: list[bytes] = []
        while url is not None:
            if len(pages) >= MAX_PAGES:
                raise RuntimeError(f"mais de {MAX_PAGES} páginas: resposta inesperada")
            if pages:
                time.sleep(self._pause)
            body = self._get(url, params)
            pages.append(body)
            url = _next_page_url(body)
            if url is not None and not url.startswith(f"{self._base_url}/"):
                raise RuntimeError("a próxima página aponta para outro endereço: parado")
            params = None  # the next page URL already carries every parameter
        return pages

    def _get(self, url: str, params: dict[str, str] | None) -> bytes:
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


def _next_page_url(body: bytes) -> str | None:
    try:
        payload: Any = json.loads(body)
    except ValueError:
        return None  # the normalizer reports the bad page; nothing more to fetch
    if not isinstance(payload, dict):
        return None
    nxt: object = cast("dict[str, object]", payload).get("next_page_url")
    return nxt if isinstance(nxt, str) and nxt else None
