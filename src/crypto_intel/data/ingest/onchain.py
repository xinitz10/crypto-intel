"""Download and store Coin Metrics daily blockchain metrics (raw pages kept, table rebuilt)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.data.connectors.coinmetrics import METRICS, CoinMetricsClient
from crypto_intel.data.normalize.onchain import ONCHAIN_SCHEMA, normalize_asset_metrics
from crypto_intel.data.storage import atomic_write, data_dir, write_raw_once

SOURCE = "coinmetrics"
KEYS = ("asset", "metric", "event_time")
REVISION_TOLERANCE = 1e-9


def onchain_path(root: Path) -> Path:
    return root / "normalized" / "onchain" / "asset_metrics_1d.parquet"


class OnchainShrankError(RuntimeError):
    """The new answer lost values we already had: nothing is overwritten."""


@dataclass(frozen=True)
class OnchainAssetSummary:
    asset: str
    metrics: int
    first: str
    last: str


@dataclass(frozen=True)
class OnchainReport:
    rows: int
    assets: list[OnchainAssetSummary]
    revised: int  # stored values the source changed in this download
    raw_files: list[Path]


def ingest_onchain(
    client: CoinMetricsClient, clock: Clock, root: Path | None = None
) -> OnchainReport:
    root = root or data_dir()
    now = clock.now()
    pages = client.asset_metrics_pages()
    df = normalize_asset_metrics(pages, METRICS, ingest_time=now)  # fails closed first
    stored = load_onchain(root)
    if not stored.is_empty():
        lost = stored.select(KEYS).join(df.select(KEYS), on=list(KEYS), how="anti")
        if lost.height:
            raise OnchainShrankError(
                f"a resposta nova não tem {lost.height} valor(es) que já estavam guardados"
            )
    revised = _count_revised(stored, df)
    stamp = f"{now:%Y%m%dT%H%M%SZ}"
    folder = root / "raw" / SOURCE / "asset_metrics_1d" / f"{now:%Y/%m/%d}"
    raw_files: list[Path] = []
    for i, page in enumerate(pages):
        digest = hashlib.sha256(page).hexdigest()[:12]
        path = folder / f"{stamp}_p{i:03d}_{digest}.json"
        write_raw_once(path, page)
        raw_files.append(path)
    atomic_write(onchain_path(root), df.write_parquet)
    summary = (
        df.group_by("asset")
        .agg(
            pl.col("metric").n_unique().alias("metrics"),
            pl.col("event_time").min().dt.date().cast(pl.String).alias("first"),
            pl.col("event_time").max().dt.date().cast(pl.String).alias("last"),
        )
        .sort("asset")
    )
    return OnchainReport(
        rows=df.height,
        assets=[OnchainAssetSummary(**r) for r in summary.iter_rows(named=True)],
        revised=revised,
        raw_files=raw_files,
    )


def _count_revised(stored: pl.DataFrame, new: pl.DataFrame) -> int:
    if stored.is_empty():
        return 0
    both = stored.select(*KEYS, old=pl.col("value")).join(new.select(*KEYS, "value"), on=list(KEYS))
    change = (both["value"] - both["old"]).abs() / both["old"].abs().clip(lower_bound=1.0)
    return int((change > REVISION_TOLERANCE).sum())


def load_onchain(root: Path | None = None) -> pl.DataFrame:
    path = onchain_path(root or data_dir())
    return pl.read_parquet(path) if path.exists() else pl.DataFrame(schema=ONCHAIN_SCHEMA)
