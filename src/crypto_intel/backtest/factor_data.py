"""Daily factors read from the stored tables, each with its ``available_time``.

* ``medo-ganancia``: Fear & Greed index (Alternative.me), 0 to 100.
* ``stablecoins-30d``: change of the dollar stablecoin supply over 30 days (DefiLlama),
  known only when both days are known.
* ``mvrv``: MVRV of the coin itself (Coin Metrics; BTC and ETH only).
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import polars as pl

from crypto_intel.backtest.factors import Point
from crypto_intel.data.ingest.liquidity import load_stablecoin_supply
from crypto_intel.data.ingest.onchain import load_onchain
from crypto_intel.data.ingest.sentiment import load_fear_greed

FACTORS = {
    "medo-ganancia": "índice de Medo e Ganância (0 a 100; Alternative.me)",
    "stablecoins-30d": "variação em 30 dias do dinheiro em stablecoins (DefiLlama)",
    "mvrv": "MVRV da própria moeda (Coin Metrics; só BTC e ETH)",
}
STABLE_DAYS = 30
MVRV_METRIC = "CapMVRVCur"
QUOTE = "USDT"


class FactorDataError(ValueError):
    """The factor is unknown or its data was not downloaded."""


def factor_points(name: str, symbol: str, root: Path | None = None) -> list[Point]:
    if name == "medo-ganancia":
        df = load_fear_greed(root)
        return _points(df)
    if name == "stablecoins-30d":
        return _stablecoin_change(load_stablecoin_supply(root))
    if name == "mvrv":
        asset = symbol.removesuffix(QUOTE).lower()
        if asset not in ("btc", "eth"):
            raise FactorDataError("o MVRV só existe para BTC e ETH")
        df = load_onchain(root).filter(
            (pl.col("asset") == asset) & (pl.col("metric") == MVRV_METRIC)
        )
        return _points(df)
    raise FactorDataError(f"fator desconhecido '{name}'. Disponíveis: {', '.join(FACTORS)}")


def _points(df: pl.DataFrame) -> list[Point]:
    return [
        Point(a, float(v), e)
        for a, v, e in zip(df["available_time"], df["value"], df["event_time"], strict=True)
    ]


def _stablecoin_change(df: pl.DataFrame) -> list[Point]:
    days = {
        e: (a, float(v))
        for e, a, v in zip(df["event_time"], df["available_time"], df["usd_pegged"], strict=True)
    }
    out: list[Point] = []
    for day, (avail, value) in sorted(days.items()):
        before = days.get(day - timedelta(days=STABLE_DAYS))
        if before is None or before[1] <= 0:
            continue
        out.append(Point(max(avail, before[0]), value / before[1] - 1, day))
    return out
