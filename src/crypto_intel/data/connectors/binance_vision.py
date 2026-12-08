"""Downloader for Binance's free historical archive (data.binance.vision).

Each archive is a ZIP with a sibling ``.CHECKSUM`` file (``<sha256>  <filename>``).
Downloads are verified before being stored in the immutable raw layer.

Path layout (verified 2026-12-08 by listing the public bucket):
``data/<market>/<period>/<dataset>/<SYMBOL>[/<interval>]/<file>.zip`` where
``<file>`` is ``SYMBOL[-interval]-dataset-suffix`` except for klines
(``SYMBOL-interval-date``).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from pathlib import Path

import httpx

from crypto_intel.core.market import BarInterval, MarketType
from crypto_intel.data.storage import (
    data_dir,
    sha256_bytes,
    sha256_file,
    update_manifest,
    write_raw_once,
)

DEFAULT_BASE_URL = "https://data.binance.vision"
BASE_URL_ENV = "CI_BINANCE_VISION_URL"
SOURCE = "binance_vision"


class ChecksumMismatchError(ValueError):
    """The downloaded archive does not match its published SHA-256."""


class ArchiveNotFoundError(LookupError):
    """The archive does not exist (e.g. not published yet or symbol not listed)."""


class Period(StrEnum):
    MONTHLY = "monthly"
    DAILY = "daily"


class Dataset(StrEnum):
    KLINES = "klines"
    FUNDING_RATE = "fundingRate"  # USD-M only, monthly only
    METRICS = "metrics"  # USD-M only, daily only (OI, long/short ratios, 5 min)


@dataclass(frozen=True)
class VisionArchive:
    """One archive file on data.binance.vision."""

    market: MarketType
    dataset: Dataset
    period: Period
    symbol: str
    day: date  # first day of the month for monthly archives
    interval: BarInterval | None = None  # klines only

    def __post_init__(self) -> None:
        if (self.dataset is Dataset.KLINES) != (self.interval is not None):
            raise ValueError("interval is required for klines and forbidden otherwise")
        if self.period is Period.MONTHLY and self.day.day != 1:
            raise ValueError("monthly archives must use the first day of the month")

    @property
    def _date_part(self) -> str:
        return f"{self.day:%Y-%m}" if self.period is Period.MONTHLY else f"{self.day:%Y-%m-%d}"

    @property
    def filename(self) -> str:
        if self.interval is not None:  # klines (enforced in __post_init__)
            return f"{self.symbol}-{self.interval.value}-{self._date_part}.zip"
        return f"{self.symbol}-{self.dataset.value}-{self._date_part}.zip"

    @property
    def _relative_dir(self) -> str:
        base = f"{self.market.value}/{self.period.value}/{self.dataset.value}/{self.symbol}"
        return f"{base}/{self.interval.value}" if self.interval else base

    @property
    def remote_path(self) -> str:
        return f"data/{self._relative_dir}/{self.filename}"

    def local_path(self, root: Path) -> Path:
        return (
            root
            / "raw"
            / SOURCE
            / self._relative_dir.replace("futures/um", "futures_um")
            / (self.filename)
        )


def kline_archive(
    symbol: str, interval: BarInterval, day: date, period: Period = Period.MONTHLY
) -> VisionArchive:
    return VisionArchive(MarketType.SPOT, Dataset.KLINES, period, symbol.upper(), day, interval)


@dataclass(frozen=True)
class DownloadResult:
    archive: VisionArchive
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


def days_in_month(month: date, until: date | None = None) -> list[date]:
    """Every day of ``month`` (optionally stopping at ``until``, inclusive)."""
    first = date(month.year, month.month, 1)
    days: list[date] = []
    current = first
    while current.month == first.month and (until is None or current <= until):
        days.append(current)
        current += timedelta(days=1)
    return days


def parse_checksum(text: str, expected_filename: str) -> str:
    parts = text.strip().split()
    if len(parts) != 2 or parts[1] != expected_filename or len(parts[0]) != 64:
        raise ValueError(f"unexpected CHECKSUM format: {text!r}")
    return parts[0].lower()


class BinanceVisionClient:
    """Small HTTP client with retries and exponential backoff. Safe to share across threads."""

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

    def download(self, archive: VisionArchive, root: Path | None = None) -> DownloadResult:
        """Download, verify and store one archive in the raw layer (idempotent).

        If an identical raw file is already stored, the network is not used.
        """
        root = root or data_dir()
        path = archive.local_path(root)
        if path.exists():
            # Raw files were verified when stored and are immutable: no need to re-download.
            return DownloadResult(archive, path, sha256_file(path), downloaded=False)
        payload = self._get(archive.remote_path)
        checksum_text = self._get(archive.remote_path + ".CHECKSUM").decode("utf-8")
        expected = parse_checksum(checksum_text, archive.filename)
        actual = sha256_bytes(payload)
        if actual != expected:
            raise ChecksumMismatchError(f"{archive.filename}: expected {expected}, got {actual}")
        written = write_raw_once(path, payload)
        update_manifest(
            path.parent / "manifest.json",  # one small manifest per archive folder
            path,
            {"source_url": f"{self._base_url}/{archive.remote_path}"},
        )
        return DownloadResult(archive=archive, path=path, sha256=actual, downloaded=written)
