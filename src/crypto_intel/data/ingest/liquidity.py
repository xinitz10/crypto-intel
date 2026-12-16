"""Download and store the stablecoin supply (raw answer kept, normalized table rebuilt)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from crypto_intel.core.clock import Clock
from crypto_intel.data.connectors.defillama import DefiLlamaClient
from crypto_intel.data.normalize.liquidity import (
    STABLECOIN_SCHEMA,
    normalize_stablecoin_supply,
)
from crypto_intel.data.storage import atomic_write, data_dir, write_raw_once

SOURCE = "defillama"
REVISION_TOLERANCE = 1e-6  # relative change below this is rounding, not a revision


def stablecoin_supply_path(root: Path) -> Path:
    return root / "normalized" / "liquidity" / "stablecoin_supply.parquet"


class StablecoinShrankError(RuntimeError):
    """The new answer lost days we already had: nothing is overwritten."""


@dataclass(frozen=True)
class StablecoinReport:
    rows: int
    first: str | None
    last: str | None
    last_value: float | None
    gaps: int  # missing days between the first and the last
    revised: int  # stored days whose value the source changed in this download
    raw_file: Path


def ingest_stablecoin_supply(
    client: DefiLlamaClient, clock: Clock, root: Path | None = None
) -> StablecoinReport:
    root = root or data_dir()
    now = clock.now()
    raw = client.stablecoin_supply_raw()
    df = normalize_stablecoin_supply(raw, ingest_time=now)  # fails closed before writing
    stored = load_stablecoin_supply(root)
    lost = set(stored["event_time"].to_list()) - set(df["event_time"].to_list())
    if lost:  # a shorter answer than what we already have: keep the old table, stop
        raise StablecoinShrankError(
            f"a resposta nova não tem {len(lost)} dia(s) que já estavam guardados"
        )
    revised = _count_revised(stored, df)
    digest = hashlib.sha256(raw).hexdigest()[:12]
    raw_file = (
        root
        / "raw"
        / SOURCE
        / "stablecoincharts_all"
        / f"{now:%Y/%m/%d}"
        / f"{now:%Y%m%dT%H%M%SZ}_{digest}.json"
    )
    write_raw_once(raw_file, raw)
    atomic_write(stablecoin_supply_path(root), df.write_parquet)
    days = df["event_time"].dt.date()
    gaps = 0
    if df.height > 1:
        gaps = (days[-1] - days[0]).days + 1 - df.height
    return StablecoinReport(
        rows=df.height,
        first=None if df.is_empty() else f"{days[0]}",
        last=None if df.is_empty() else f"{days[-1]}",
        last_value=None if df.is_empty() else float(df["usd_pegged"][-1]),
        gaps=gaps,
        revised=revised,
        raw_file=raw_file,
    )


def _count_revised(stored: pl.DataFrame, new: pl.DataFrame) -> int:
    if stored.is_empty():
        return 0
    both = stored.select("event_time", old="usd_pegged").join(
        new.select("event_time", "usd_pegged"), on="event_time"
    )
    change = (both["usd_pegged"] - both["old"]).abs() / both["old"].abs().clip(lower_bound=1.0)
    return int((change > REVISION_TOLERANCE).sum())


def load_stablecoin_supply(root: Path | None = None) -> pl.DataFrame:
    path = stablecoin_supply_path(root or data_dir())
    return pl.read_parquet(path) if path.exists() else pl.DataFrame(schema=STABLECOIN_SCHEMA)
