"""Benchmark of the M2 card: an equal basket of the universe, rebuilt every month.

Each month starts with the same amount in every coin of that month's universe (only coins
with a candle on the first day); the basket then drifts with the prices until the next
month. Daily closes, **no fees or spread**: it flatters the benchmark a little, which is
the conservative side when comparing a strategy that pays costs against it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from crypto_intel.reporting.metrics import EquityPoint


def equal_basket(
    closes: Mapping[str, Mapping[datetime, float]],
    months: Iterable[tuple[datetime, frozenset[str]]],
    days: list[datetime],
    capital: float = 4000.0,
) -> list[EquityPoint]:
    """Equity at each of ``days`` (close times) of a monthly rebuilt equal-weight basket."""
    starts = sorted(months, key=lambda m: m[0])
    equity = capital
    units: dict[str, float] = {}
    last: dict[str, float] = {}
    out: list[EquityPoint] = []
    month_idx = -1
    for day in days:
        # value the basket with today's closes (a coin without a candle keeps its last price)
        for inst in units:
            price = closes.get(inst, {}).get(day)
            if price is not None:
                last[inst] = price
        if units:
            equity = sum(units[i] * last[i] for i in units)
        # rebuild when a new month of the universe has started
        while month_idx + 1 < len(starts) and starts[month_idx + 1][0] <= day:
            month_idx += 1
            members = [i for i in sorted(starts[month_idx][1]) if day in closes.get(i, {})]
            if members:
                share = equity / len(members)
                units = {i: share / closes[i][day] for i in members}
                last = {i: closes[i][day] for i in members}
        out.append(EquityPoint(day, equity, invested=bool(units)))
    return out
