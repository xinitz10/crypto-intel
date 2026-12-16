"""Normalize Coin Metrics daily asset metrics into a long point-in-time table.

One row per (asset, metric, day). A day's value is only known once the day is over **and**
Coin Metrics has finished computing it: ``available_time`` is the latest of the day's end,
``AssetEODCompletionTime`` (when the day's data was complete) and the value's own
``-status-time`` (for "reviewable" metrics such as exchange flows, the time of the version we
got). Without a completion time, two days after the day starts (conservative). Values that
Coin Metrics later reviews replace the early ("flash") ones in its history, so the stored
history is the latest version; each raw answer is kept, so from now on every download is a
real record of what was known.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import polars as pl

COMPLETION_METRIC = "AssetEODCompletionTime"
DAY = timedelta(days=1)
FALLBACK_DELAY = timedelta(days=2)
ONCHAIN_SCHEMA: dict[str, pl.DataType] = {
    "asset": pl.String(),
    "metric": pl.String(),
    "event_time": pl.Datetime("us", "UTC"),
    "available_time": pl.Datetime("us", "UTC"),
    "ingest_time": pl.Datetime("us", "UTC"),
    "value": pl.Float64(),
    "status": pl.String(),
}


class OnchainFormatError(ValueError):
    """The answer is not in the documented format: nothing is stored (fail closed)."""


def _parse_time(text: str) -> datetime:
    # "2026-12-15T00:00:00.000000000Z" (nanoseconds): keep up to microseconds
    head, _, frac = text.rstrip("Z").partition(".")
    base = datetime.fromisoformat(head).replace(tzinfo=UTC)
    return base + timedelta(microseconds=int((frac + "000000")[:6])) if frac else base


def normalize_asset_metrics(
    pages: list[bytes], metrics: tuple[str, ...], ingest_time: datetime
) -> pl.DataFrame:
    out: list[dict[str, object]] = []
    for page in pages:
        try:
            payload: Any = json.loads(page)
            rows = cast("list[Any]", payload["data"])
            if not isinstance(rows, list):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise TypeError("data")
        except (ValueError, KeyError, TypeError) as exc:
            raise OnchainFormatError(f"página fora do formato documentado: {exc}") from exc
        for row in rows:
            out.extend(_rows(row, metrics, ingest_time))
    df = pl.DataFrame(out, schema=ONCHAIN_SCHEMA).sort("asset", "metric", "event_time")
    if df.select(pl.struct("asset", "metric", "event_time").is_duplicated().any()).item():
        raise OnchainFormatError("dia repetido na resposta")
    return df


def _rows(row: Any, metrics: tuple[str, ...], ingest_time: datetime) -> list[dict[str, object]]:
    try:
        asset = str(row["asset"])
        day = _parse_time(str(row["time"]))
        completion_raw = row.get(COMPLETION_METRIC)
        completion = (
            None if completion_raw is None else datetime.fromtimestamp(int(completion_raw), tz=UTC)
        )
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise OnchainFormatError(f"linha fora do formato: {str(row)[:200]}") from exc
    if day.hour or day.minute or day.second or day.microsecond:
        raise OnchainFormatError(f"dia fora da meia-noite UTC: {day.isoformat()}")
    base = day + FALLBACK_DELAY if completion is None else max(day + DAY, completion)
    out: list[dict[str, object]] = []
    for metric in metrics:
        if metric == COMPLETION_METRIC or metric not in row:
            continue
        raw = row[metric]
        if raw is None:
            continue  # metric not defined for this asset/day (e.g. HashRate for ETH)
        try:
            value = float(raw)
            status_time = row.get(f"{metric}-status-time")
            available = base if status_time is None else max(base, _parse_time(str(status_time)))
        except (ValueError, TypeError) as exc:
            raise OnchainFormatError(f"{asset} {metric} {day.date()}: valor {raw!r}") from exc
        if math.isnan(value):
            raise OnchainFormatError(f"{asset} {metric} {day.date()}: valor vazio")
        if available > ingest_time:
            continue  # not final yet at download time
        status = row.get(f"{metric}-status")
        out.append(
            {
                "asset": asset,
                "metric": metric,
                "event_time": day,
                "available_time": available,
                "ingest_time": ingest_time,
                "value": value,
                "status": None if status is None else str(status),
            }
        )
    return out
