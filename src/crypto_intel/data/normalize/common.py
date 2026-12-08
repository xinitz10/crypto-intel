"""Helpers shared by the normalizers."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import polars as pl

MICROSECONDS_THRESHOLD = 10**14  # ms epoch ~1.7e12; µs epoch ~1.7e15


def read_zip_csv_bytes(path: Path) -> bytes:
    """Return the bytes of the single CSV inside a ZIP archive."""
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if n.endswith(".csv")]
        if len(names) != 1:
            raise ValueError(f"expected exactly one CSV in {path}, found {names}")
        return zf.read(names[0])


def read_zip_csv(
    path: Path, schema_overrides: dict[str, pl.DataType] | None = None
) -> pl.DataFrame:
    """Read a ZIP whose CSV has a header row."""
    return pl.read_csv(io.BytesIO(read_zip_csv_bytes(path)), schema_overrides=schema_overrides)


def epoch_to_utc(column: str) -> pl.Expr:
    """Epoch integer in ms or µs (detected by magnitude) -> UTC datetime[µs]."""
    col = pl.col(column)
    micros = pl.when(col >= MICROSECONDS_THRESHOLD).then(col).otherwise(col * 1000)
    return micros.cast(pl.Datetime("us")).dt.replace_time_zone("UTC")
