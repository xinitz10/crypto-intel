"""Downloader for Binance's free historical archive (data.binance.vision).

Each archive is a ZIP with a sibling ``.CHECKSUM`` file (``<sha256>  <filename>``).
Downloads are verified before being stored in the immutable raw layer.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx

from crypto_intel.core.market import BarInterval, MarketType
from crypto_intel.data.storage import data_dir, sha256_bytes, update_manifest, write_raw_once

DEFAULT_BASE_URL = "https://data.binance.vision"
BASE_URL_ENV = "CI_BINANCE_VISION_URL"
SOURCE = "binance_vision"


class ChecksumMismatchError(ValueError):
    """The downloaded archive does not match its published SHA-256."""


class ArchiveNotFoundError(LookupError):
    """The archive does not exist (e.g. month not published yet or symbol not listed)."""


@dataclass(frozen=True)
class KlineArchive:
    """One monthly klines archive."""

    market: MarketType
    symbol: str
    interval: BarInterval
    month: date  # first day of the month

    @property
    def filename(self) -> str:
        return f"{self.symbol}-{self.interval.value}-{self.month:%Y-%m}.zip"

    @property
    def remote_path(self) -> str:
        return (
            f"data/{self.market.value}/monthly/klines/"
            f"{self.symbol}/{self.interval.value}/{self.filename}"
        )

    def local_path(self, root: Path) -> Path:
        market_dir = self.market.value.replace("/", "_")
        return (
            root
            / "raw"
            / SOURCE
            / market_dir
            / "klines"
            / self.symbol
            / self.interval.value
            / self.filename
        )


@dataclass(frozen=True)
class DownloadResult:
    archive: KlineArchive
    path: Path
    sha256: str
    downloaded: bool  # False when an identical file was already stored


def months_between(start: date, end: date) -> list[date]:
    """Inclusive list of first-of-month dates from ``start`` to ``end``."""
    current = date(start.year, start.month, 1)
    last = date(end.year, end.month, 1)
    months: list[date] = []
    while current <= last:
        months.append(current)
        current = date(current.year + (current.month // 12), current.month % 12 + 1, 1)
    return months


def parse_checksum(text: str, expected_filename: str) -> str:
    parts = text.strip().split()
    if len(parts) != 2 or parts[1] != expected_filename or len(parts[0]) != 64:
        raise ValueError(f"unexpected CHECKSUM format: {text!r}")
    return parts[0].lower()


class BinanceVisionClient:
    """Small HTTP client with retries and exponential backoff."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        base_url: str | None = None,
        max_retries: int = 4,
        backoff_seconds: float = 1.0,
    ) -> None:
        self._client = client or httpx.Client(timeout=60.0, follow_redirects=True)
        self._base_url = (base_url or os.environ.get(BASE_URL_ENV, DEFAULT_BASE_URL)).rstrip("/")
        self._max_retries = max_retries
        self._backoff = backoff_seconds

    def _get(self, path: str) -> bytes:
        url = f"{self._base_url}/{path}"
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.get(url)
            except httpx.TransportError:
                if attempt == self._max_retries:
                    raise
            else:
                if response.status_code == 404:
                    raise ArchiveNotFoundError(url)
                if response.status_code < 500 and response.status_code != 429:
                    response.raise_for_status()
                    return response.content
                if attempt == self._max_retries:
                    response.raise_for_status()
            time.sleep(self._backoff * (2**attempt))
        raise RuntimeError("unreachable")  # pragma: no cover

    def download(self, archive: KlineArchive, root: Path | None = None) -> DownloadResult:
        """Download, verify and store one archive in the raw layer (idempotent)."""
        root = root or data_dir()
        payload = self._get(archive.remote_path)
        checksum_text = self._get(archive.remote_path + ".CHECKSUM").decode("utf-8")
        expected = parse_checksum(checksum_text, archive.filename)
        actual = sha256_bytes(payload)
        if actual != expected:
            raise ChecksumMismatchError(f"{archive.filename}: expected {expected}, got {actual}")
        path = archive.local_path(root)
        written = write_raw_once(path, payload)
        update_manifest(
            root / "raw" / SOURCE / "manifest.json",
            path,
            {"source_url": f"{self._base_url}/{archive.remote_path}"},
        )
        return DownloadResult(archive=archive, path=path, sha256=actual, downloaded=written)
