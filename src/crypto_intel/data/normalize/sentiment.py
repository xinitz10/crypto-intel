"""Normalize the Fear & Greed answer into a point-in-time table.

Each value is stamped with the start of its UTC day (``timestamp``). How late in the day
it is published is not documented, so the value only counts as known at the **end** of
that day (``available_time`` = day start + 1 day). Conservative: a strategy deciding at
the daily close sees yesterday's value, never today's.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import polars as pl

PUBLICATION_DELAY = timedelta(days=1)
FEAR_GREED_SCHEMA: dict[str, pl.DataType] = {
    "event_time": pl.Datetime("us", "UTC"),
    "available_time": pl.Datetime("us", "UTC"),
    "ingest_time": pl.Datetime("us", "UTC"),
    "value": pl.Int64(),
    "classification": pl.String(),
}


class FearGreedFormatError(ValueError):
    """The answer is not in the documented format: nothing is stored (fail closed)."""


def normalize_fear_greed(raw: bytes, ingest_time: datetime) -> pl.DataFrame:
    try:
        payload = json.loads(raw)
        error = payload.get("metadata", {}).get("error")
        rows = payload["data"]
    except (ValueError, KeyError, AttributeError) as exc:
        raise FearGreedFormatError(f"resposta fora do formato documentado: {exc}") from exc
    if error:
        raise FearGreedFormatError(f"a API respondeu com erro: {error}")
    out: list[dict[str, object]] = []
    for row in rows:
        try:
            day = datetime.fromtimestamp(int(row["timestamp"]), tz=UTC)
            value = int(row["value"])
        except (KeyError, ValueError, TypeError) as exc:
            raise FearGreedFormatError(f"linha fora do formato: {row!r}") from exc
        if not 0 <= value <= 100:
            raise FearGreedFormatError(f"valor fora de 0 a 100: {value}")
        out.append(
            {
                "event_time": day,
                "available_time": day + PUBLICATION_DELAY,
                "ingest_time": ingest_time,
                "value": value,
                "classification": str(row.get("value_classification", "")),
            }
        )
    df = pl.DataFrame(out, schema=FEAR_GREED_SCHEMA).sort("event_time")
    if df["event_time"].is_duplicated().any():
        raise FearGreedFormatError("dia repetido na resposta")
    return df
