"""Daily stress test of the portfolio (F4.09, SPEC section 11).

"If this happened right now, how much would the portfolio lose?" Each scenario is applied
to the positions and cash held at the moment, with the latest prices:

* BTC falls 30% in 24 hours (only BTC moves);
* altcoins (every coin but BTC) fall 50%; the +50% side only helps a long/flat book;
* everything falls 30% together (correlations going to 1);
* the cash stablecoin (USDT) loses 10% of its value (depeg): the cash loses 10%; coins
  priced in USDT keep their value in dollars;
* exchange frozen: nothing is lost on paper, but everything on the exchange is stuck;
  shown apart, it is about access, not price;
* extreme funding: the project trades spot only, without derivatives, so it does not apply.

Money in ``Decimal``. The numbers are "what if", not forecasts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

BTC = "BTC"
BTC_DROP = Decimal("0.30")
ALT_DROP = Decimal("0.50")
ALL_DROP = Decimal("0.30")
DEPEG = Decimal("0.10")
ZERO = Decimal(0)


@dataclass(frozen=True)
class StressResult:
    key: str
    label: str  # plain pt-BR
    loss: Decimal  # in the cash currency (USDT), >= 0
    share: Decimal  # loss / total value (0.12 = 12%)
    market: bool = True  # False: not a price loss (frozen exchange, not applicable)


def _value(holdings: Mapping[str, Decimal], prices: Mapping[str, Decimal]) -> dict[str, Decimal]:
    missing = sorted(a for a, q in holdings.items() if q and a not in prices)
    if missing:  # fail closed: a coin without price would hide its risk
        raise ValueError(f"sem preço para {', '.join(missing)}")
    return {a: q * prices[a] for a, q in holdings.items() if q}


def stress_portfolio(
    cash: Decimal, holdings: Mapping[str, Decimal], prices: Mapping[str, Decimal]
) -> list[StressResult]:
    """Loss of each scenario for ``cash`` (USDT) plus ``holdings`` (coin -> quantity)."""
    values = _value(holdings, prices)
    total = cash + sum(values.values(), ZERO)

    def result(key: str, label: str, loss: Decimal, market: bool = True) -> StressResult:
        share = loss / total if total > 0 else ZERO
        return StressResult(key, label, loss, share, market)

    btc = values.get(BTC, ZERO)
    alts = sum((v for a, v in values.items() if a != BTC), ZERO)
    return [
        result("btc_30", "BTC cai 30% em 24 horas", btc * BTC_DROP),
        result("alts_50", "outras moedas (fora o BTC) caem 50%", alts * ALT_DROP),
        result("all_30", "tudo cai 30% junto (correlações indo a 1)", (btc + alts) * ALL_DROP),
        result("depeg_10", "USDT perde 10% do valor (depeg)", max(cash, ZERO) * DEPEG),
        result(
            "exchange_frozen",
            "corretora congelada: o valor fica preso, sem perda de preço",
            total,
            market=False,
        ),
        result("funding", "funding extremo: não se aplica (só spot, sem derivativos)", ZERO, False),
    ]


def worst(results: list[StressResult]) -> StressResult | None:
    market = [r for r in results if r.market]
    return max(market, key=lambda r: r.loss) if market else None
