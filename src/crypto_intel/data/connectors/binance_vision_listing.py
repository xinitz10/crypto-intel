"""Listing of data.binance.vision via its public S3 bucket API.

data.binance.vision itself only serves files; the listing that its web page uses is the
public S3 endpoint below (verified 2026-12-08). Responses are paginated (1000 entries)
with ``IsTruncated``/``NextMarker``.
"""

from __future__ import annotations

import os
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import httpx

DEFAULT_LIST_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
LIST_URL_ENV = "CI_BINANCE_VISION_LIST_URL"
_NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}


@dataclass(frozen=True)
class Listing:
    prefixes: list[str]  # "sub-folders" directly under the prefix
    keys: list[str]  # files directly under the prefix


class BinanceVisionLister:
    def __init__(
        self,
        client: httpx.Client | None = None,
        list_url: str | None = None,
        max_retries: int = 4,
        backoff_seconds: float = 1.0,
    ) -> None:
        self._client = client or httpx.Client(timeout=60.0)
        self._url = (list_url or os.environ.get(LIST_URL_ENV, DEFAULT_LIST_URL)).rstrip("/")
        self._max_retries = max_retries
        self._backoff = backoff_seconds

    def _get(self, params: dict[str, str]) -> bytes:
        """GET with retries on network errors, 429 and 5xx (exponential backoff)."""
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.get(self._url, params=params)
            except httpx.TransportError:
                if attempt == self._max_retries:
                    raise
            else:
                if response.status_code < 500 and response.status_code != 429:
                    response.raise_for_status()
                    return response.content
                if attempt == self._max_retries:
                    response.raise_for_status()
            time.sleep(self._backoff * (2**attempt))
        raise RuntimeError("unreachable")  # pragma: no cover

    def list(self, prefix: str) -> Listing:
        """List one level under ``prefix`` (which must end with '/'), following pagination."""
        prefixes: list[str] = []
        keys: list[str] = []
        marker = ""
        while True:
            params = {"delimiter": "/", "prefix": prefix}
            if marker:
                params["marker"] = marker
            root = ET.fromstring(self._get(params))  # noqa: S314 - trusted structure, no entities
            prefixes += [p.text or "" for p in root.findall("s3:CommonPrefixes/s3:Prefix", _NS)]
            keys += [k.text or "" for k in root.findall("s3:Contents/s3:Key", _NS)]
            truncated = root.findtext("s3:IsTruncated", default="false", namespaces=_NS)
            if truncated != "true":
                return Listing(prefixes=prefixes, keys=keys)
            marker = (
                root.findtext("s3:NextMarker", default="", namespaces=_NS)
                or ((prefixes or keys)[-1])
            )

    def spot_kline_symbols(self) -> list[str]:
        """Every spot symbol that ever had kline archives (includes delisted ones)."""
        base = "data/spot/monthly/klines/"
        return sorted(p[len(base) :].strip("/") for p in self.list(base).prefixes)

    def kline_months(self, symbol: str, interval: str) -> list[str]:
        """Months (YYYY-MM) with a monthly kline archive for ``symbol``/``interval``."""
        prefix = f"data/spot/monthly/klines/{symbol}/{interval}/"
        stem = f"{symbol}-{interval}-"
        return sorted(
            k.rsplit("/", 1)[-1][len(stem) : len(stem) + 7]
            for k in self.list(prefix).keys
            if k.endswith(".zip")
        )
