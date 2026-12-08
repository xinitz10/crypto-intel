"""Per-sleeve ledger in exact decimals (F2.04).

Each sleeve has its own ledger: cash in the quote asset (USDT), asset balances, the
average cost of each asset and every fee. Rules:

* nothing goes negative (spot, no leverage): a fill that would overdraw is rejected
  before anything changes (fail closed);
* fees are part of the cost: a buy's fee raises the average cost, a sell's fee lowers the
  proceeds. A fee paid in another asset (BNB) is valued at the price given by the caller
  and that asset is "spent" at its own average cost;
* every balance change is written to a journal; ``reconcile()`` rebuilds the balances
  from it and must match;
* identity checked by property tests: ``equity - net deposits == realized + unrealized``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from crypto_intel.core.events import Fill, OrderSide, SleeveId

ZERO = Decimal(0)
# cost taken out of a lot is rounded to 1e-12 of the quote asset, so every stored number
# has a bounded number of digits and sums stay exact (no 28-digit division tails)
COST_STEP = Decimal("1e-12")


class LedgerError(ValueError):
    """A fill or movement cannot be booked; nothing was changed."""


class InsufficientBalanceError(LedgerError):
    pass


@dataclass(frozen=True)
class JournalEntry:
    time: datetime
    ref: str
    asset: str
    delta: Decimal
    kind: str  # deposit | withdrawal | trade | fee


@dataclass
class Lot:
    quantity: Decimal = ZERO
    cost: Decimal = ZERO  # total cost in quote, fees included

    @property
    def average_cost(self) -> Decimal:
        return self.cost / self.quantity if self.quantity else ZERO

    def cost_of(self, quantity: Decimal) -> Decimal:
        """Cost of ``quantity`` units at the average cost (the whole cost for the whole lot)."""
        if quantity >= self.quantity:
            return self.cost
        return (self.cost * quantity / self.quantity).quantize(COST_STEP)


@dataclass
class Ledger:
    sleeve: SleeveId
    quote: str = "USDT"
    balances: dict[str, Decimal] = field(default_factory=dict[str, Decimal])
    lots: dict[str, Lot] = field(default_factory=dict[str, Lot])
    realized_pnl: Decimal = ZERO
    fees_quote: Decimal = ZERO  # every fee valued in quote at the time it was paid
    net_deposits: Decimal = ZERO  # value of deposits minus withdrawals, in quote
    journal: list[JournalEntry] = field(default_factory=list[JournalEntry])
    _trade_ids: set[str] = field(default_factory=set[str])

    # -- external movements ---------------------------------------------------------

    def deposit(
        self, time: datetime, asset: str, amount: Decimal, price: Decimal | None = None
    ) -> None:
        """Add capital. A non-quote asset needs its price in quote (its cost basis)."""
        if amount <= ZERO:
            raise LedgerError("deposit must be positive")
        value = amount if asset == self.quote else amount * self._price(asset, price)
        self._move(time, f"deposit:{asset}", asset, amount, "deposit")
        if asset != self.quote:
            lot = self.lots.setdefault(asset, Lot())
            lot.quantity += amount
            lot.cost += value
        self.net_deposits += value

    def withdraw(self, time: datetime, amount: Decimal) -> None:
        """Take quote cash out of the sleeve (e.g. profit withdrawal)."""
        if amount <= ZERO:
            raise LedgerError("withdrawal must be positive")
        self._require(self.quote, amount)
        self._move(time, f"withdraw:{self.quote}", self.quote, -amount, "withdrawal")
        self.net_deposits -= amount

    # -- fills ----------------------------------------------------------------------

    def apply_fill(self, fill: Fill, fee_asset_price: Decimal | None = None) -> bool:
        """Book one execution. Returns False (no change) for an already booked trade."""
        if fill.sleeve != self.sleeve:
            raise LedgerError(f"fill for sleeve {fill.sleeve}, ledger is {self.sleeve}")
        key = f"{fill.instrument}:{fill.trade_id}"
        if key in self._trade_ids:
            return False
        base = self.base_asset(fill.instrument)
        qty, notional, fee = fill.quantity, fill.notional, fill.fee
        fee_asset = fill.fee_asset
        fee_value = self._fee_value(fill, base, fee_asset_price)

        # check everything first: a rejected fill changes nothing
        needs: dict[str, Decimal] = defaultdict(Decimal)
        if fill.side is OrderSide.BUY:
            needs[self.quote] += notional
        else:
            needs[base] += qty
        needs[fee_asset] += fee
        if fill.side is OrderSide.BUY:
            needs[base] -= qty  # a fee in the base asset comes out of what was just bought
        else:
            needs[self.quote] -= notional  # a fee in USDT comes out of the proceeds
        for asset, amount in needs.items():
            self._require(asset, amount)

        lot = self.lots.setdefault(base, Lot())
        if fill.side is OrderSide.BUY:
            self._move(fill.event_time, key, self.quote, -notional, "trade")
            self._move(fill.event_time, key, base, qty, "trade")
            lot.quantity += qty
            lot.cost += notional
        else:
            removed = lot.cost_of(qty)
            self._move(fill.event_time, key, base, -qty, "trade")
            self._move(fill.event_time, key, self.quote, notional, "trade")
            self.realized_pnl += notional - removed
            lot.quantity -= qty
            lot.cost -= removed
        self._book_fee(fill, key, base, fee_value)
        if lot.quantity == ZERO:
            lot.cost = ZERO
        self._trade_ids.add(key)
        return True

    def _book_fee(self, fill: Fill, key: str, base: str, fee_value: Decimal) -> None:
        fee, fee_asset = fill.fee, fill.fee_asset
        if fee == ZERO:
            return
        self._move(fill.event_time, key, fee_asset, -fee, "fee")
        self.fees_quote += fee_value
        buying = fill.side is OrderSide.BUY
        if fee_asset == self.quote:
            if buying:
                self.lots[base].cost += fee  # part of the purchase price
            else:
                self.realized_pnl -= fee
            return
        fee_lot = self.lots.setdefault(fee_asset, Lot())
        spent_cost = fee_lot.cost_of(fee)
        fee_lot.quantity -= fee
        fee_lot.cost -= spent_cost
        if fee_lot.quantity == ZERO:
            fee_lot.cost = ZERO
        if fee_asset == base and buying:
            fee_lot.cost += spent_cost  # fewer units, same total cost
            return
        # a fee paid with base (on a sell) or with another asset (BNB) is a disposal
        # of that asset at no proceeds: it costs what those units had cost
        if fee_asset == base:
            self.realized_pnl -= spent_cost
        elif buying:
            self.realized_pnl += fee_value - spent_cost
            self.lots[base].cost += fee_value
        else:
            self.realized_pnl -= spent_cost

    # -- views ----------------------------------------------------------------------

    def base_asset(self, instrument: str) -> str:
        symbol = instrument.split(":", 1)[-1]
        if not symbol.endswith(self.quote) or symbol == self.quote:
            raise LedgerError(f"{instrument} is not quoted in {self.quote}")
        return symbol[: -len(self.quote)]

    def balance(self, asset: str) -> Decimal:
        return self.balances.get(asset, ZERO)

    @property
    def cash(self) -> Decimal:
        return self.balance(self.quote)

    def equity(self, prices: Mapping[str, Decimal]) -> Decimal:
        """Cash plus every asset at the given prices (in quote). Missing price = error."""
        total = self.cash
        for asset, qty in self.balances.items():
            if asset != self.quote and qty:
                total += qty * self._price(asset, prices.get(asset))
        return total

    def unrealized_pnl(self, prices: Mapping[str, Decimal]) -> Decimal:
        return sum(
            (
                lot.quantity * self._price(a, prices.get(a)) - lot.cost
                for a, lot in self.lots.items()
                if lot.quantity
            ),
            ZERO,
        )

    def reconcile(self) -> dict[str, Decimal]:
        """Differences between balances and the journal (empty dict = all good)."""
        rebuilt: dict[str, Decimal] = defaultdict(Decimal)
        for entry in self.journal:
            rebuilt[entry.asset] += entry.delta
        assets = set(rebuilt) | set(self.balances)
        return {a: self.balance(a) - rebuilt[a] for a in assets if self.balance(a) != rebuilt[a]}

    # -- helpers --------------------------------------------------------------------

    def _fee_value(self, fill: Fill, base: str, fee_asset_price: Decimal | None) -> Decimal:
        if fill.fee_asset == self.quote:
            return fill.fee
        if fill.fee_asset == base:
            return fill.fee * fill.price
        return fill.fee * self._price(fill.fee_asset, fee_asset_price)

    def _price(self, asset: str, price: Decimal | None) -> Decimal:
        if price is None or price <= ZERO:
            raise LedgerError(f"price of {asset} in {self.quote} is required")
        return price

    def _require(self, asset: str, amount: Decimal) -> None:
        if amount > ZERO and self.balance(asset) < amount:
            raise InsufficientBalanceError(
                f"{self.sleeve}: needs {amount} {asset}, has {self.balance(asset)}"
            )

    def _move(self, time: datetime, ref: str, asset: str, delta: Decimal, kind: str) -> None:
        self.balances[asset] = self.balance(asset) + delta
        self.journal.append(JournalEntry(time, ref, asset, delta, kind))
