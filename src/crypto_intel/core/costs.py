"""Trading cost model (F2.05): fee + half spread + size-dependent slippage, in USDT.

All three are paid on every order. For a market order of ``notional`` USDT:

* fee = notional x taker rate (maker rate for orders that rest in the book);
* half spread = notional x spread / 2 (crossing from mid to the best price);
* slippage = notional x max(linear, square root), with
  linear = 0.5 x (notional / depth_1pct) x 1%: if the book held ``depth_1pct`` USDT spread
  evenly over the 1% band, an order of that size would move the price by the whole 1% and
  pay on average half of it; and
  square root = 0.2 x sqrt(notional / depth_1pct) x 1%: real books are thinner near the
  top than an even spread, so small orders pay more than the linear rule says.
  The 0.2 came from the first calibration (13 real books, 2026-12-08, 100 to 20,000
  USDT): with it the model never charged less than the real book; with the linear rule
  alone it undercharged in 16 of 65 cases (up to 2.7x). One snapshot only: re-check it
  with ``ci backtest costs`` as more books are stored.

Unknown spread or depth for a symbol falls back to deliberately pessimistic defaults.
``cost_to_risk`` = round-trip cost / money at risk; SPEC §0 rejects trades above 0.20.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

ZERO = Decimal(0)
BPS = Decimal(10_000)
BAND = Decimal("0.01")
HALF = Decimal("0.5")


class FeeTier(BaseModel):
    model_config = ConfigDict(frozen=True)

    maker: Decimal = Field(ge=ZERO, lt=Decimal("0.01"))
    taker: Decimal = Field(ge=ZERO, lt=Decimal("0.01"))
    maker_with_bnb: Decimal = Field(ge=ZERO, lt=Decimal("0.01"))
    taker_with_bnb: Decimal = Field(ge=ZERO, lt=Decimal("0.01"))


class FeeSchedule(BaseModel):
    """Effective maker/taker rates for the active tier."""

    model_config = ConfigDict(frozen=True)

    maker: Decimal
    taker: Decimal
    source: str = ""


def load_fee_schedule(path: Path) -> FeeSchedule:
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    tiers = {name: FeeTier.model_validate(t) for name, t in raw["tiers"].items()}
    tier = tiers[raw["active_tier"]]
    if raw.get("pay_fees_with_bnb", False):
        return FeeSchedule(
            maker=tier.maker_with_bnb, taker=tier.taker_with_bnb, source=str(raw.get("source"))
        )
    return FeeSchedule(maker=tier.maker, taker=tier.taker, source=str(raw.get("source")))


@dataclass(frozen=True)
class CostEstimate:
    fee: Decimal
    half_spread: Decimal
    slippage: Decimal

    @property
    def total(self) -> Decimal:
        return self.fee + self.half_spread + self.slippage

    def __add__(self, other: CostEstimate) -> CostEstimate:
        return CostEstimate(
            self.fee + other.fee,
            self.half_spread + other.half_spread,
            self.slippage + other.slippage,
        )


@dataclass(frozen=True)
class CostModel:
    fees: FeeSchedule
    spread_bps: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    depth_1pct: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    default_spread_bps: Decimal = Decimal(10)  # the universe's maximum
    default_depth_1pct: Decimal = Decimal(50_000)  # the universe's minimum
    impact_factor: Decimal = Decimal(1)
    sqrt_coefficient: Decimal = Decimal("0.2")

    def estimate(self, symbol: str, notional: Decimal, *, maker: bool = False) -> CostEstimate:
        """Cost of one order. A maker order pays the maker fee and no spread or slippage
        (it waits in the book); whether it fills at all is the broker's problem."""
        if notional < ZERO:
            raise ValueError("notional must not be negative")
        if maker:
            return CostEstimate(notional * self.fees.maker, ZERO, ZERO)
        spread = self.spread_bps.get(symbol, self.default_spread_bps) / BPS
        depth = self.depth_1pct.get(symbol, self.default_depth_1pct)
        if depth <= ZERO:
            raise ValueError(f"depth for {symbol} must be positive")
        share = notional / depth
        rate = max(HALF * share, self.sqrt_coefficient * share.sqrt()) * BAND
        slippage = notional * rate * self.impact_factor
        return CostEstimate(notional * self.fees.taker, notional * spread * HALF, slippage)

    def round_trip(self, symbol: str, notional: Decimal) -> CostEstimate:
        """Enter and leave with market orders of the same size (pessimistic)."""
        leg = self.estimate(symbol, notional)
        return leg + leg


def cost_to_risk(round_trip_cost: Decimal, risk_amount: Decimal) -> Decimal:
    """Round-trip cost as a fraction of the money lost if the stop is hit."""
    if risk_amount <= ZERO:
        raise ValueError("risk must be positive (a trade needs a stop below the entry)")
    return round_trip_cost / risk_amount
