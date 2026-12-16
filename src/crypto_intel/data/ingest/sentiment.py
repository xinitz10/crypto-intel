"""Download and store the Fear & Greed history (raw answer kept, normalized table rebuilt)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.data.connectors.alternative_me import AlternativeMeClient
from crypto_intel.data.normalize.sentiment import FEAR_GREED_SCHEMA, normalize_fear_greed
from crypto_intel.data.storage import atomic_write, data_dir, write_raw_once

SOURCE = "alternative_me"


def fear_greed_path(root: Path) -> Path:
    return root / "normalized" / "sentiment" / "fear_greed.parquet"


class FearGreedShrankError(RuntimeError):
    """The new answer lost days we already had: nothing is overwritten."""


@dataclass(frozen=True)
class FearGreedReport:
    rows: int
    first: str | None
    last: str | None
    gaps: int  # missing days between the first and the last
    raw_file: Path


def ingest_fear_greed(
    client: AlternativeMeClient, clock: Clock, root: Path | None = None
) -> FearGreedReport:
    root = root or data_dir()
    now = clock.now()
    raw = client.fear_greed_raw()
    df = normalize_fear_greed(raw, ingest_time=now)  # fails closed before writing anything
    stored = load_fear_greed(root)
    lost = set(stored["event_time"].to_list()) - set(df["event_time"].to_list())
    if lost:  # a shorter answer than what we already have: keep the old table, stop
        raise FearGreedShrankError(
            f"a resposta nova não tem {len(lost)} dia(s) que já estavam guardados"
        )
    digest = hashlib.sha256(raw).hexdigest()[:12]
    raw_file = (
        root / "raw" / SOURCE / "fng" / f"{now:%Y/%m/%d}" / f"{now:%Y%m%dT%H%M%SZ}_{digest}.json"
    )
    write_raw_once(raw_file, raw)
    atomic_write(fear_greed_path(root), df.write_parquet)
    days = df["event_time"].dt.date()
    gaps = 0
    if df.height > 1:
        span = (days[-1] - days[0]).days + 1
        gaps = span - df.height
    return FearGreedReport(
        rows=df.height,
        first=None if df.is_empty() else f"{days[0]}",
        last=None if df.is_empty() else f"{days[-1]}",
        gaps=gaps,
        raw_file=raw_file,
    )


def load_fear_greed(root: Path | None = None) -> pl.DataFrame:
    path = fear_greed_path(root or data_dir())
    return pl.read_parquet(path) if path.exists() else pl.DataFrame(schema=FEAR_GREED_SCHEMA)
