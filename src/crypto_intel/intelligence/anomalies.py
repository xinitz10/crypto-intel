"""Market anomalies (SPEC 13, F5.04): days far outside what the recent past looked like.

Two detectors, both using only data known at the close of each day (point-in-time):

* ``price_volume_anomalies``: each day's log return and log quote volume are compared with
  the previous ``window`` days (the day itself is not in its own reference). A distance of
  ``z`` standard deviations at or above ``watch_z`` is "atenção"; at or above ``alert_z``
  it is "alerta".
* ``peg_anomalies``: for a pair of two dollar stablecoins (e.g. USDCUSDT), days whose low or
  high moved more than ``watch`` / ``alert`` away from 1. The level comes from where the day
  CLOSED (a stablecoin that stayed away from 1 until the close is the real problem); a day
  that closed near 1 (less than ``watch`` away) is only an isolated spike, reported apart
  and never above "atenção", because one stray trade is not a stablecoin losing its value.

Research and monitoring only (floats); nothing here sends orders.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

WINDOW = 90
WATCH_Z = 3.0
ALERT_Z = 4.0
PEG_WATCH = 0.005
PEG_ALERT = 0.02


class Level(StrEnum):
    WATCH = "atenção"
    ALERT = "alerta"


@dataclass(frozen=True)
class Anomaly:
    day: datetime
    level: Level
    what: str
    value: float  # z (price/volume); peg: distance of the close from 1 (spike: of the extreme)


def _z(value: float, ref: Sequence[float]) -> float:
    n = len(ref)
    mean = sum(ref) / n
    var = sum((x - mean) ** 2 for x in ref) / (n - 1)
    return math.nan if var <= 0 else (value - mean) / math.sqrt(var)


def _level(score: float, watch: float, alert: float) -> Level | None:
    if math.isnan(score) or score < watch:
        return None
    return Level.ALERT if score >= alert else Level.WATCH


def price_volume_anomalies(
    days: Sequence[datetime],
    closes: Sequence[float],
    volumes: Sequence[float],
    window: int = WINDOW,
    watch_z: float = WATCH_Z,
    alert_z: float = ALERT_Z,
) -> list[Anomaly]:
    if not (len(days) == len(closes) == len(volumes)):
        raise ValueError("séries de tamanhos diferentes")
    rets = [math.nan] + [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    logv = [math.log(v) if v > 0 else math.nan for v in volumes]
    out: list[Anomaly] = []
    for i in range(window + 1, len(days)):
        past_r = [r for r in rets[i - window : i] if not math.isnan(r)]
        past_v = [v for v in logv[i - window : i] if not math.isnan(v)]
        if len(past_r) >= window // 2 and not math.isnan(rets[i]):
            z = _z(rets[i], past_r)
            lvl = _level(abs(z), watch_z, alert_z)
            if lvl is not None:
                what = "queda fora do normal" if z < 0 else "alta fora do normal"
                out.append(Anomaly(days[i], lvl, what, z))
        if len(past_v) >= window // 2 and not math.isnan(logv[i]):
            z = _z(logv[i], past_v)
            lvl = _level(z, watch_z, alert_z)  # only unusually HIGH volume matters here
            if lvl is not None:
                out.append(Anomaly(days[i], lvl, "volume fora do normal", z))
    return out


PEG_CLOSED_OFF = "fechou longe de 1"
PEG_SPIKE = "pico isolado (fechou perto de 1)"


def peg_anomalies(
    days: Sequence[datetime],
    lows: Sequence[float],
    highs: Sequence[float],
    closes: Sequence[float],
    watch: float = PEG_WATCH,
    alert: float = PEG_ALERT,
) -> list[Anomaly]:
    if not (len(days) == len(lows) == len(highs) == len(closes)):
        raise ValueError("séries de tamanhos diferentes")
    out: list[Anomaly] = []
    for day, low, high, close in zip(days, lows, highs, closes, strict=True):
        dist = max(abs(low - 1), abs(high - 1))
        lvl = _level(dist, watch, alert)
        if lvl is None:
            continue
        off = abs(close - 1)
        if off >= watch:
            out.append(Anomaly(day, _level(off, watch, alert) or Level.WATCH, PEG_CLOSED_OFF, off))
        else:
            out.append(Anomaly(day, Level.WATCH, PEG_SPIKE, dist))
    return out


def episodes(anomalies: Sequence[Anomaly], gap_days: int = 3) -> list[list[Anomaly]]:
    """Group anomalies a few days apart into one episode (a crisis spans several days)."""
    ordered = sorted(anomalies, key=lambda a: a.day)
    out: list[list[Anomaly]] = []
    for a in ordered:
        if out and (a.day - out[-1][-1].day).days <= gap_days:
            out[-1].append(a)
        else:
            out.append([a])
    return out
