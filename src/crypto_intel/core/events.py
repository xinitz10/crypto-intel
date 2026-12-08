"""Domain events exchanged between the engine components (F2.01).

Every event is immutable and carries three clocks of its own:

* ``event_time``: when the thing happened in the world (e.g. a candle closed);
* ``available_time``: the earliest moment the system may know about it (point-in-time);
* ``event_id`` / ``correlation_id`` / ``causation_id``: to trace a chain
  Bar -> Signal -> TargetPosition -> RiskDecision -> OrderIntent -> OrderUpdate/Fill.

The same classes are used in backtest, paper and live. Money and quantities are ``Decimal``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from crypto_intel.core.clock import ensure_utc
from crypto_intel.core.market import BarInterval

ZERO = Decimal(0)


class SleeveId(StrEnum):
    LONG = "long"
    MEDIUM = "medium"
    SHORT = "short"


class Direction(StrEnum):
    """Spot only: a strategy either wants to hold the asset or to be out of it."""

    LONG = "LONG"
    FLAT = "FLAT"


class OrderSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class OrderStatus(StrEnum):
    NEW = "NEW"
    SUBMITTED = "SUBMITTED"
    ACCEPTED = "ACCEPTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"

    @property
    def is_final(self) -> bool:
        return self in _FINAL_STATUSES


_FINAL_STATUSES = frozenset(
    {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED, OrderStatus.EXPIRED}
)

PositiveDecimal = Annotated[Decimal, Field(gt=ZERO)]
NonNegativeDecimal = Annotated[Decimal, Field(ge=ZERO)]


class Event(BaseModel):
    """Common fields. ``available_time`` can never be earlier than ``event_time``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(min_length=1)
    event_time: datetime
    available_time: datetime
    correlation_id: str | None = None
    causation_id: str | None = None

    @field_validator("event_time", "available_time")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _known_after_it_happened(self) -> Self:
        if self.available_time < self.event_time:
            raise ValueError(
                f"available_time {self.available_time.isoformat()} is before event_time "
                f"{self.event_time.isoformat()}"
            )
        return self


class Bar(Event):
    """One closed candle. ``event_time`` = close time; ``open_time`` = start of the candle."""

    instrument: str
    interval: BarInterval
    open_time: datetime
    open: PositiveDecimal
    high: PositiveDecimal
    low: PositiveDecimal
    close: PositiveDecimal
    volume: NonNegativeDecimal
    quote_volume: NonNegativeDecimal
    trades: int = Field(ge=0)
    taker_buy_volume: NonNegativeDecimal | None = None  # base volume bought at market

    @field_validator("open_time")
    @classmethod
    def _utc_open(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError(f"inconsistent OHLC for {self.instrument} at {self.open_time}")
        if self.event_time <= self.open_time:
            raise ValueError("a bar closes after it opens")
        return self


class Signal(Event):
    """What a strategy wants: hold (LONG) or leave (FLAT) an instrument. It never sizes."""

    sleeve: SleeveId
    strategy_id: str = Field(min_length=1)
    strategy_version: str = Field(min_length=1)
    instrument: str
    direction: Direction
    strength: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)
    horizon: timedelta
    valid_until: datetime
    invalidation_price: Decimal | None = Field(default=None, gt=ZERO)
    rationale: dict[str, float | str] = Field(default_factory=dict[str, float | str])

    @field_validator("valid_until")
    @classmethod
    def _utc_valid(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def _valid_window(self) -> Self:
        if self.valid_until <= self.available_time:
            raise ValueError("a signal must be valid for some time after it is known")
        if self.horizon <= timedelta(0):
            raise ValueError("horizon must be positive")
        return self


class TargetPosition(Event):
    """Quantity of the asset a sleeve wants to hold (spot: never negative)."""

    sleeve: SleeveId
    strategy_id: str = Field(min_length=1)
    instrument: str
    target_qty: NonNegativeDecimal
    signal_id: str = Field(min_length=1)
    stop_price: Decimal | None = Field(default=None, gt=ZERO)


class RiskCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    passed: bool
    detail: str = ""


class RiskDecision(Event):
    """The risk engine's verdict on a target. Only an approved decision can become an order."""

    target_id: str = Field(min_length=1)
    approved: bool
    adjusted_qty: Decimal | None = Field(default=None, ge=ZERO)
    checks: tuple[RiskCheckResult, ...] = ()

    @model_validator(mode="after")
    def _qty_iff_approved(self) -> Self:
        if self.approved and self.adjusted_qty is None:
            raise ValueError("an approved decision must say the approved quantity")
        if not self.approved and self.adjusted_qty is not None:
            raise ValueError("a vetoed decision cannot carry a quantity")
        if not self.approved and all(c.passed for c in self.checks):
            raise ValueError("a vetoed decision must name at least one failed check")
        return self


class OrderIntent(Event):
    """An order the execution engine may send. Always linked to an approved RiskDecision."""

    client_order_id: str = Field(min_length=1)
    sleeve: SleeveId
    instrument: str
    side: OrderSide
    order_type: OrderType
    quantity: PositiveDecimal
    limit_price: Decimal | None = Field(default=None, gt=ZERO)
    risk_decision_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def _price_iff_limit(self) -> Self:
        if (self.order_type is OrderType.LIMIT) != (self.limit_price is not None):
            raise ValueError("limit_price is required for LIMIT orders and only for them")
        return self


class OrderUpdate(Event):
    client_order_id: str = Field(min_length=1)
    status: OrderStatus
    filled_qty: NonNegativeDecimal
    reason: str | None = None


class Fill(Event):
    """One execution. ``fee`` is charged in ``fee_asset`` (USDT, the base asset or BNB)."""

    client_order_id: str = Field(min_length=1)
    trade_id: str = Field(min_length=1)
    sleeve: SleeveId
    instrument: str
    side: OrderSide
    quantity: PositiveDecimal
    price: PositiveDecimal
    fee: NonNegativeDecimal
    fee_asset: str = Field(min_length=1)
    is_maker: bool

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price
