"""Normalize DefiLlama's stablecoin supply into a point-in-time table.

Each point is stamped with the start of its UTC day. The newest point is the day still in
progress, so a value only counts as known at the **end** of its day (``available_time`` =
day start + 1 day) and days that have not ended at download time are dropped: the table
only holds closed days. ``usd_pegged`` is the dollar value of all dollar-pegged coins
(``totalCirculatingUSD.peggedUSD``), the money "parked" in crypto waiting to be used.

DefiLlama rebuilds its history when it adds coins or fixes a source, so old values may
change between downloads (a backfill, not what was known at the time). Every raw answer is
kept, so from now on each download is a real snapshot of what was known.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import polars as pl

PUBLICATION_DELAY = timedelta(days=1)
STABLECOIN_SCHEMA: dict[str, pl.DataType] = {
    "event_time": pl.Datetime("us", "UTC"),
    "available_time": pl.Datetime("us", "UTC"),
    "ingest_time": pl.Datetime("us", "UTC"),
    "usd_pegged": pl.Float64(),
}


class StablecoinFormatError(ValueError):
    """The answer is not in the documented format: nothing is stored (fail closed)."""


def normalize_stablecoin_supply(raw: bytes, ingest_time: datetime) -> pl.DataFrame:
    try:
        rows: Any = json.loads(raw)
    except ValueError as exc:
        raise StablecoinFormatError(f"resposta não é JSON: {exc}") from exc
    if not isinstance(rows, list):
        raise StablecoinFormatError("resposta fora do formato documentado (esperava uma lista)")
    rows = cast("list[Any]", rows)
    out: list[dict[str, object]] = []
    for row in rows:
        try:
            day = datetime.fromtimestamp(int(row["date"]), tz=UTC)
            value = float(row["totalCirculatingUSD"]["peggedUSD"])
        except (KeyError, ValueError, TypeError) as exc:
            raise StablecoinFormatError(f"linha fora do formato: {str(row)[:200]}") from exc
        if day.hour or day.minute or day.second:
            raise StablecoinFormatError(f"data fora da meia-noite UTC: {day.isoformat()}")
        if not value >= 0:  # also rejects NaN
            raise StablecoinFormatError(f"valor inválido em {day.date()}: {value}")
        available = day + PUBLICATION_DELAY
        if available > ingest_time:
            continue  # the day is not over yet: its value is still moving
        out.append(
            {
                "event_time": day,
                "available_time": available,
                "ingest_time": ingest_time,
                "usd_pegged": value,
            }
        )
    df = pl.DataFrame(out, schema=STABLECOIN_SCHEMA).sort("event_time")
    if df["event_time"].is_duplicated().any():
        raise StablecoinFormatError("dia repetido na resposta")
    return df
