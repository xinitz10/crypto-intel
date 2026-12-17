"""Daily data from outside the price (F5.02) added to the feature rows, point-in-time.

Each value is read as of the row's ``available_time`` (the candle close): only what was
already published, and nothing older than ``MAX_AGE`` (3 days) from the day it measures.
Missing data (not downloaded, or an asset without it) simply leaves the feature empty, and
the score engine then shows no score for that dimension.

Feature -> factor (see ``backtest/factor_data.py``):

* ``fear_greed``: Fear & Greed index (the whole market);
* ``stablecoins_30d``: change of the dollar stablecoin supply in 30 days (the whole market);
* ``mvrv``: the coin's own MVRV (BTC and ETH);
* ``exchange_netflow_30d``: coins into exchanges minus out, 30 days, share of supply.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from crypto_intel.backtest.factor_data import FactorDataError, factor_points
from crypto_intel.backtest.factors import MAX_AGE, Point, as_of
from crypto_intel.features.engine import FeatureRow

EXTERNAL_FEATURES: dict[str, str] = {
    "fear_greed": "medo-ganancia",
    "stablecoins_30d": "stablecoins-30d",
    "mvrv": "mvrv",
    "exchange_netflow_30d": "fluxo-exchanges-30d",
}
MARKET_WIDE = ("medo-ganancia", "stablecoins-30d")


def _points(factor: str, symbol: str, root: Path | None) -> list[Point]:
    try:
        return factor_points(factor, symbol, root)
    except FactorDataError:
        return []  # not available for this asset: the feature stays empty


def attach_external(rows: Sequence[FeatureRow], root: Path | None = None) -> list[FeatureRow]:
    """Copies of ``rows`` (same order) with the external features in ``values``."""
    by_inst: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        by_inst[r.instrument].append(i)
    shared = {f: _points(f, "BTCUSDT", root) for f in MARKET_WIDE}
    extra: list[dict[str, float | None]] = [{} for _ in rows]
    for inst, idx in by_inst.items():
        symbol = inst.split(":")[-1]
        times = [rows[i].available_time for i in idx]
        for feature, factor in EXTERNAL_FEATURES.items():
            points = shared[factor] if factor in shared else _points(factor, symbol, root)
            values = as_of(points, times, MAX_AGE) if points else [None] * len(idx)
            for i, v in zip(idx, values, strict=True):
                extra[i][feature] = v
    return [
        FeatureRow(r.instrument, r.open_time, r.available_time, {**r.values, **e})
        for r, e in zip(rows, extra, strict=True)
    ]


SOURCE_NAMES: tuple[tuple[str, str, str], ...] = (
    # (label, factor, symbol used to read it)
    ("Medo e Ganância (Alternative.me)", "medo-ganancia", "BTCUSDT"),
    ("Stablecoins (DefiLlama)", "stablecoins-30d", "BTCUSDT"),
    ("Blockchain do BTC (Coin Metrics)", "mvrv", "BTCUSDT"),
    ("Blockchain do ETH (Coin Metrics)", "mvrv", "ETHUSDT"),
)


def external_freshness(now: datetime, root: Path | None = None) -> list[tuple[str, str]]:
    """(source, text) per source: last day measured and whether the notes can still use it.

    A value older than ``MAX_AGE`` (from the day it measures) no longer counts, so its
    notes become n/d: that is "atrasado"."""
    out: list[tuple[str, str]] = []
    for label, factor, symbol in SOURCE_NAMES:
        points = _points(factor, symbol, root)
        if not points:
            out.append((label, "não baixado (as notas dele ficam n/d)"))
            continue
        last = max(p.event for p in points)
        late = now - last > MAX_AGE
        state = (
            "atrasado: as notas dele ficam n/d até atualizar (ci report daily)"
            if late
            else "em dia"
        )
        out.append((label, f"último dia medido {last:%d/%m/%Y}, {state}"))
    return out
