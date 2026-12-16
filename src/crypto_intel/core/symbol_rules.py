"""Per-symbol trading rules from Binance ``exchangeInfo`` (pure: no I/O).

Filter semantics verified 2026-12-08 at
https://developers.binance.com/docs/binance-spot-api-docs/filters:

- PRICE_FILTER: ``minPrice <= price <= maxPrice`` and ``price % tickSize == 0``
  (a value of 0 disables that rule);
- LOT_SIZE: ``minQty <= qty <= maxQty`` and ``qty % stepSize == 0``;
- MARKET_LOT_SIZE: the same, for MARKET orders only;
- NOTIONAL: ``minNotional <= price * qty <= maxNotional``; ``applyMinToMarket`` /
  ``applyMaxToMarket`` say whether each bound applies to MARKET orders;
- MIN_NOTIONAL (older form): ``price * qty >= minNotional``.

Money and quantities are ``Decimal`` (project rule); rounding is always toward zero so an
order is never larger than intended.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, Decimal
from typing import Any

ZERO = Decimal(0)


@dataclass(frozen=True)
class SymbolRules:
    symbol: str
    status: str
    base_asset: str
    quote_asset: str
    spot_allowed: bool
    tick_size: Decimal
    min_price: Decimal
    max_price: Decimal
    step_size: Decimal
    min_qty: Decimal
    max_qty: Decimal
    market_step_size: Decimal
    market_min_qty: Decimal
    market_max_qty: Decimal
    min_notional: Decimal
    max_notional: Decimal
    min_notional_applies_to_market: bool
    max_notional_applies_to_market: bool

    @property
    def tradable(self) -> bool:
        return self.status == "TRADING" and self.spot_allowed


def _filters(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(f["filterType"]): f for f in raw.get("filters", [])}


def _dec(block: dict[str, Any] | None, key: str) -> Decimal:
    if not block or key not in block:
        return ZERO
    return Decimal(str(block[key]))


def parse_symbol(raw: dict[str, Any]) -> SymbolRules:
    f = _filters(raw)
    price, lot = f.get("PRICE_FILTER"), f.get("LOT_SIZE")
    market_lot = f.get("MARKET_LOT_SIZE") or lot
    notional = f.get("NOTIONAL")
    legacy = f.get("MIN_NOTIONAL")
    if notional:
        min_notional = _dec(notional, "minNotional")
        max_notional = _dec(notional, "maxNotional")
        to_market = bool(notional.get("applyMinToMarket", True))
        max_to_market = bool(notional.get("applyMaxToMarket", False))
    else:
        min_notional = _dec(legacy, "minNotional")
        max_notional = ZERO
        to_market = bool(legacy.get("applyToMarket", True)) if legacy else False
        max_to_market = False
    return SymbolRules(
        symbol=str(raw["symbol"]),
        status=str(raw["status"]),
        base_asset=str(raw["baseAsset"]),
        quote_asset=str(raw["quoteAsset"]),
        spot_allowed=bool(raw.get("isSpotTradingAllowed", False)),
        tick_size=_dec(price, "tickSize"),
        min_price=_dec(price, "minPrice"),
        max_price=_dec(price, "maxPrice"),
        step_size=_dec(lot, "stepSize"),
        min_qty=_dec(lot, "minQty"),
        max_qty=_dec(lot, "maxQty"),
        market_step_size=_dec(market_lot, "stepSize"),
        market_min_qty=_dec(market_lot, "minQty"),
        market_max_qty=_dec(market_lot, "maxQty"),
        min_notional=min_notional,
        max_notional=max_notional,
        min_notional_applies_to_market=to_market,
        max_notional_applies_to_market=max_to_market,
    )


def parse_exchange_info(data: dict[str, Any]) -> list[SymbolRules]:
    return [parse_symbol(s) for s in data.get("symbols", [])]


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Largest multiple of ``step`` that is <= ``value`` (``step`` 0 = no rounding)."""
    if step == ZERO:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def round_price(rules: SymbolRules, price: Decimal) -> Decimal:
    return floor_to_step(price, rules.tick_size)


def round_quantity(rules: SymbolRules, qty: Decimal, *, market: bool = False) -> Decimal:
    return floor_to_step(qty, rules.market_step_size if market else rules.step_size)


def order_violations(
    rules: SymbolRules, price: Decimal, qty: Decimal, *, market: bool = False
) -> list[str]:
    """Reasons Binance would reject this order (empty list = passes every filter).

    For MARKET orders ``price`` is the reference price used for the notional checks.
    """
    problems: list[str] = []
    if not rules.tradable:
        problems.append(f"par não negociável (status {rules.status})")
    if not market:
        if rules.min_price and price < rules.min_price:
            problems.append(f"preço abaixo do mínimo {rules.min_price}")
        if rules.max_price and price > rules.max_price:
            problems.append(f"preço acima do máximo {rules.max_price}")
        if rules.tick_size and price % rules.tick_size != ZERO:
            problems.append(f"preço fora do passo {rules.tick_size}")
    step = rules.market_step_size if market else rules.step_size
    min_qty = rules.market_min_qty if market else rules.min_qty
    max_qty = rules.market_max_qty if market else rules.max_qty
    if min_qty and qty < min_qty:
        problems.append(f"quantidade abaixo do mínimo {min_qty}")
    if max_qty and qty > max_qty:
        problems.append(f"quantidade acima do máximo {max_qty}")
    if step and qty % step != ZERO:
        problems.append(f"quantidade fora do passo {step}")
    notional = price * qty
    min_applies = not market or rules.min_notional_applies_to_market
    if min_applies and rules.min_notional and notional < rules.min_notional:
        problems.append(f"valor da ordem abaixo do mínimo {rules.min_notional}")
    max_applies = not market or rules.max_notional_applies_to_market
    if max_applies and rules.max_notional and notional > rules.max_notional:
        problems.append(f"valor da ordem acima do máximo {rules.max_notional}")
    return problems


def for_history(rules: dict[str, SymbolRules]) -> dict[str, SymbolRules]:
    """Rules to simulate the past: a pair delisted today was tradable while it was in the
    universe, so its status is treated as TRADING (price and size filters are kept).
    Only for backtests; the paper robot and real orders use the rules as they are."""
    return {k: replace(r, status="TRADING", spot_allowed=True) for k, r in rules.items()}
