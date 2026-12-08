"""Order-book liquidity metrics from a REST depth snapshot (SPEC §6.2 universe filters).

- spread_bps: (best ask - best bid) / mid, in basis points (1 bp = 0.01%);
- depth_*_1pct: quote value (USDT) resting within ±1% of mid on each side;
- depth_1pct: the smaller side, since a round trip needs both.

A snapshot holds only ``limit`` levels per side. When the last level is still inside the
±1% band the depth is a lower bound (``truncated``); the caller can ask for more levels.

There is no free historical order-book archive for Binance spot, so these filters apply to
live snapshots only. Snapshots are stored with ``available_time`` so they become
point-in-time history from now on.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

BAND = Decimal("0.01")
BPS = Decimal(10_000)


@dataclass(frozen=True)
class LiquiditySnapshot:
    symbol: str
    best_bid: Decimal
    best_ask: Decimal
    spread_bps: Decimal
    depth_bid_1pct: Decimal
    depth_ask_1pct: Decimal
    truncated: bool
    levels: int

    @property
    def depth_1pct(self) -> Decimal:
        return min(self.depth_bid_1pct, self.depth_ask_1pct)


class EmptyBookError(ValueError):
    """The book has no bids or no asks (halted or illiquid pair)."""


def _levels(side: list[list[str]]) -> list[tuple[Decimal, Decimal]]:
    return [(Decimal(price), Decimal(qty)) for price, qty, *_ in side]


def measure(symbol: str, depth: dict[str, Any]) -> LiquiditySnapshot:
    bids = _levels(depth.get("bids", []))
    asks = _levels(depth.get("asks", []))
    if not bids or not asks:
        raise EmptyBookError(symbol)
    best_bid, best_ask = bids[0][0], asks[0][0]
    mid = (best_bid + best_ask) / 2
    low, high = mid * (1 - BAND), mid * (1 + BAND)
    bid_depth = sum((p * q for p, q in bids if p >= low), Decimal(0))
    ask_depth = sum((p * q for p, q in asks if p <= high), Decimal(0))
    truncated = bids[-1][0] >= low or asks[-1][0] <= high
    return LiquiditySnapshot(
        symbol=symbol,
        best_bid=best_bid,
        best_ask=best_ask,
        spread_bps=(best_ask - best_bid) / mid * BPS,
        depth_bid_1pct=bid_depth,
        depth_ask_1pct=ask_depth,
        truncated=truncated,
        levels=min(len(bids), len(asks)),
    )


@dataclass(frozen=True)
class BookWalk:
    """Result of buying ``notional`` USDT by taking asks from the best price up."""

    notional: Decimal
    average_price: Decimal | None  # None when the book read ran out first
    mid: Decimal

    @property
    def cost_fraction(self) -> Decimal | None:
        """Average price paid above mid, as a fraction (half spread + slippage)."""
        if self.average_price is None:
            return None
        return self.average_price / self.mid - 1


def walk_book(depth: dict[str, Any], notional: Decimal) -> BookWalk:
    """Buy ``notional`` USDT against the asks of a depth snapshot."""
    bids = _levels(depth.get("bids", []))
    asks = _levels(depth.get("asks", []))
    if not bids or not asks:
        raise EmptyBookError("book")
    mid = (bids[0][0] + asks[0][0]) / 2
    remaining = notional
    bought = Decimal(0)
    for price, qty in asks:
        take = min(remaining, price * qty)
        bought += take / price
        remaining -= take
        if remaining <= 0:
            return BookWalk(notional, notional / bought, mid)
    return BookWalk(notional, None, mid)
