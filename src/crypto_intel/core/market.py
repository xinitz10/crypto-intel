"""Market data vocabulary shared by every layer: instruments and bar intervals."""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum


class BarInterval(StrEnum):
    """Bar intervals supported by Binance klines. Value = Binance code."""

    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    H1 = "1h"
    H2 = "2h"
    H4 = "4h"
    H6 = "6h"
    H8 = "8h"
    H12 = "12h"
    D1 = "1d"

    @property
    def duration(self) -> timedelta:
        unit = self.value[-1]
        amount = int(self.value[:-1])
        if unit == "m":
            return timedelta(minutes=amount)
        if unit == "h":
            return timedelta(hours=amount)
        return timedelta(days=amount)


class MarketType(StrEnum):
    """Binance market segment as used by data.binance.vision paths."""

    SPOT = "spot"
    USDM_FUTURES = "futures/um"


def instrument_id(exchange: str, symbol: str) -> str:
    """Canonical instrument id, e.g. ``BINANCE:BTCUSDT``."""
    return f"{exchange.upper()}:{symbol.upper()}"
