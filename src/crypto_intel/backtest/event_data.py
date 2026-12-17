"""Event days for the event study, each known at the close of its day (point-in-time).

* ``queda`` / ``alta`` / ``volume``: days the anomaly detector flags (3 standard deviations
  or more against the previous 90 days; see ``intelligence/anomalies.py``).
* ``medo-extremo`` / ``ganancia-extrema``: first day the Fear & Greed index, as published by
  that close, carries Alternative.me's own label "Extreme Fear" / "Extreme Greed" (we do not
  pick a threshold of our own).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from crypto_intel.backtest.factors import MAX_AGE, Point, as_of
from crypto_intel.data.ingest.sentiment import load_fear_greed
from crypto_intel.intelligence.anomalies import price_volume_anomalies

EVENTS = {
    "queda": "dia de queda fora do normal (3 desvios ou mais abaixo dos 90 dias anteriores)",
    "alta": "dia de alta fora do normal (3 desvios ou mais acima dos 90 dias anteriores)",
    "volume": "dia de volume fora do normal (3 desvios ou mais acima dos 90 dias anteriores)",
    "medo-extremo": "primeiro dia em 'Medo Extremo' no índice de Medo e Ganância",
    "ganancia-extrema": "primeiro dia em 'Ganância Extrema' no índice de Medo e Ganância",
}
_ANOMALY = {
    "queda": "queda fora do normal",
    "alta": "alta fora do normal",
    "volume": "volume fora do normal",
}
_LABEL = {"medo-extremo": "Extreme Fear", "ganancia-extrema": "Extreme Greed"}


class EventDataError(ValueError):
    """Unknown event type or its data was not downloaded."""


def event_indices(
    kind: str,
    days: Sequence[datetime],
    closes: Sequence[float],
    volumes: Sequence[float],
    closes_at: Sequence[datetime],
    first: int,
    root: Path | None = None,
) -> list[int]:
    """Indices (from ``first`` on) of the days that are events of ``kind``. Bars before
    ``first`` only warm up the detector; ``closes_at`` is when each day's close is known."""
    if kind in _ANOMALY:
        found = price_volume_anomalies(days, closes, volumes)
        flagged = {a.day for a in found if a.what == _ANOMALY[kind]}
        return [i for i in range(first, len(days)) if days[i] in flagged]
    if kind in _LABEL:
        df = load_fear_greed(root)
        if df.is_empty():
            raise EventDataError("faltam os dados de Medo e Ganância. Rode: ci data medo-ganancia")
        label = _LABEL[kind]
        points = [
            Point(a, 1.0 if c == label else 0.0, e)
            for a, c, e in zip(
                df["available_time"], df["classification"], df["event_time"], strict=True
            )
        ]
        state = as_of(points, closes_at, MAX_AGE)
        return [
            i for i in range(max(first, 1), len(days)) if state[i] == 1.0 and state[i - 1] != 1.0
        ]
    raise EventDataError(f"evento desconhecido '{kind}'. Disponíveis: {', '.join(EVENTS)}")
