"""Position sizing v1 (F2.08): from a Signal to a TargetPosition.

For a LONG signal the quantity is the smallest of:

* **by risk**: ``risk_per_trade x sleeve_equity / (price - stop)``. If the stop
  (the signal's invalidation price) is hit, the sleeve loses ``risk_per_trade`` of its
  equity (``risco_maximo_por_trade`` in configs/base.yaml, 0.25%), before costs and gaps;
* **by allocation cap**: ``max_asset_fraction x sleeve_equity / price``;
* **by volatility target** (optional): ``vol_target / realized_vol x sleeve_equity / price``;

rounded down to the exchange's quantity step. FLAT means target 0. A LONG signal without
a stop below the price gets no position (fail closed). Signal strength and confidence do
not change the size in v1.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_intel.core.config import ProjectConfig
from crypto_intel.core.events import Direction, Signal, SleeveId, TargetPosition
from crypto_intel.core.symbol_rules import floor_to_step

ZERO = Decimal(0)


class SizingError(ValueError):
    """The signal cannot be sized safely; no position is taken."""


@dataclass(frozen=True)
class SizingConfig:
    risk_per_trade: Decimal
    max_asset_fraction: Decimal
    vol_target: Decimal | None = None

    def __post_init__(self) -> None:
        if not ZERO < self.risk_per_trade < Decimal("0.05"):
            raise SizingError("risk_per_trade must be between 0 and 5%")
        if not ZERO < self.max_asset_fraction <= 1:
            raise SizingError("max_asset_fraction must be in (0, 1]")
        if self.vol_target is not None and self.vol_target <= ZERO:
            raise SizingError("vol_target must be positive")

    @classmethod
    def from_project(
        cls,
        project: ProjectConfig,
        *,
        max_asset_fraction: Decimal | None = None,
        risk_per_trade: Decimal | None = None,
    ) -> SizingConfig:
        """Limits from the config; the keyword overrides are for simulations only."""
        cap = project.capital
        risk = risk_per_trade or Decimal(str(cap.risco_maximo_por_trade))
        if max_asset_fraction is None:
            max_asset_fraction = Decimal(str(cap.maximo_por_ativo_na_subcarteira))
        return cls(risk_per_trade=risk, max_asset_fraction=max_asset_fraction)


@dataclass(frozen=True)
class SizingResult:
    target: TargetPosition
    by_risk: Decimal | None
    by_cap: Decimal | None
    by_vol: Decimal | None
    binding: str  # which limit decided the size: risk | cap | vol | flat
    price: Decimal

    @property
    def money_at_risk(self) -> Decimal:
        stop = self.target.stop_price
        if stop is None or not self.target.target_qty:
            return ZERO
        return self.target.target_qty * (self.price - stop)


def size_signal(
    signal: Signal,
    *,
    sleeve: SleeveId,
    cfg: SizingConfig,
    price: Decimal,
    equity: Decimal,
    step_size: Decimal,
    realized_vol: Decimal | None = None,
) -> SizingResult:
    if signal.sleeve is not sleeve:
        raise SizingError(f"signal for {signal.sleeve}, constructor for {sleeve}")
    if price <= ZERO or equity < ZERO:
        raise SizingError("price must be positive and equity non-negative")

    def target(qty: Decimal, stop: Decimal | None) -> TargetPosition:
        return TargetPosition(
            event_id=f"target:{signal.event_id}",
            event_time=signal.available_time,
            available_time=signal.available_time,
            correlation_id=signal.correlation_id,
            causation_id=signal.event_id,
            sleeve=sleeve,
            strategy_id=signal.strategy_id,
            instrument=signal.instrument,
            target_qty=qty,
            signal_id=signal.event_id,
            stop_price=stop,
        )

    if signal.direction is Direction.FLAT:
        return SizingResult(target(ZERO, None), None, None, None, "flat", price)
    stop = signal.invalidation_price
    if stop is None or stop >= price:
        raise SizingError(
            f"{signal.instrument}: LONG needs a stop below the price ({stop} vs {price})"
        )
    by_risk = cfg.risk_per_trade * equity / (price - stop)
    by_cap = cfg.max_asset_fraction * equity / price
    candidates = {"risk": by_risk, "cap": by_cap}
    by_vol: Decimal | None = None
    if cfg.vol_target is not None:
        if realized_vol is None or realized_vol <= ZERO:
            raise SizingError("vol targeting is on but realized volatility is unknown")
        by_vol = cfg.vol_target / realized_vol * equity / price
        candidates["vol"] = by_vol
    binding = min(candidates, key=lambda k: candidates[k])
    qty = floor_to_step(candidates[binding], step_size)
    return SizingResult(target(qty, stop), by_risk, by_cap, by_vol, binding, price)
