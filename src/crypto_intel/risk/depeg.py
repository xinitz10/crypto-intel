"""How far USDT is from 1 US dollar (SPEC section 13: stablecoin depeg monitor).

Cash and every pair are in USDT (DECISIONS_LOG #1), so a USDT depeg hits the whole robot.
Up to three estimates of the USDT price in dollars are compared with the configured limit
(``risco.depeg_maximo_stablecoin``, 2%):

* the aggregated USDT price of DefiLlama's coins API;
* USDC's aggregated dollar price divided by Binance's USDCUSDT mid price (how many USDT one
  USDC buys where we trade);
* the USDT/USD mid price on Kraken (an exchange with a real dollar market, independent of
  DefiLlama). Its answer has no timestamp, so the time of the call is used: a frozen
  Kraken price would not be noticed as old.

The worst fresh estimate decides. Fail closed: with no fresh estimate the answer is
"sem dado", which is treated like a breach (no new risk), never like "ok".
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum

MAX_AGE = timedelta(minutes=30)


class PegLevel(StrEnum):
    OK = "ok"
    WATCH = "atenção"
    BREACH = "acima do limite"
    UNKNOWN = "sem dado"


@dataclass(frozen=True)
class PegQuote:
    source: str
    usd: Decimal  # dollars per 1 USDT
    as_of: datetime


@dataclass(frozen=True)
class PegReport:
    level: PegLevel
    worst: PegQuote | None
    deviation: Decimal | None  # |usd - 1| of the worst fresh estimate
    quotes: tuple[PegQuote, ...]
    stale: tuple[PegQuote, ...]

    @property
    def blocks_new_risk(self) -> bool:
        return self.level in (PegLevel.BREACH, PegLevel.UNKNOWN)


class PegFormatError(ValueError):
    """An answer did not have the documented shape."""


def _decimal(value: object, what: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise PegFormatError(f"{what}: valor inesperado {value!r}")
    try:
        out = Decimal(str(value))
    except InvalidOperation as exc:
        raise PegFormatError(f"{what}: valor inesperado {value!r}") from exc
    if not out.is_finite() or out <= 0:
        raise PegFormatError(f"{what}: valor inesperado {value!r}")
    return out


def llama_prices(payload: object) -> dict[str, tuple[Decimal, datetime]]:
    """``{"tether": (price, as_of), ...}`` from a ``/prices/current`` answer."""
    if not isinstance(payload, Mapping):
        raise PegFormatError("resposta da DefiLlama sem 'coins'")
    coins = payload.get("coins")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(coins, Mapping):
        raise PegFormatError("resposta da DefiLlama sem 'coins'")
    out: dict[str, tuple[Decimal, datetime]] = {}
    for key, item in coins.items():  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(key, str) or not isinstance(item, Mapping):
            raise PegFormatError("resposta da DefiLlama fora do formato")
        price = _decimal(item.get("price"), f"preço de {key}")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        stamp = item.get("timestamp")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(stamp, bool) or not isinstance(stamp, int):
            raise PegFormatError(f"horário de {key} inesperado")
        out[key.removeprefix("coingecko:")] = (price, datetime.fromtimestamp(stamp, tz=UTC))
    return out


def book_mid(payload: object) -> Decimal:
    """Mid price of a Binance ``ticker/bookTicker`` answer."""
    if not isinstance(payload, Mapping):
        raise PegFormatError("resposta da Binance fora do formato")
    bid = _decimal(payload.get("bidPrice"), "melhor compra")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    ask = _decimal(payload.get("askPrice"), "melhor venda")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    if ask < bid:
        raise PegFormatError("livro da Binance invertido")
    return (bid + ask) / 2


def kraken_mid(payload: object) -> Decimal:
    """Mid price of a Kraken ``/0/public/Ticker`` answer for one pair."""
    if not isinstance(payload, Mapping):
        raise PegFormatError("resposta da Kraken fora do formato")
    errors = payload.get("error")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if errors:
        raise PegFormatError(f"a Kraken respondeu com erro: {errors}")
    result = payload.get("result")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(result, Mapping) or len(result) != 1:  # pyright: ignore[reportUnknownArgumentType]
        raise PegFormatError("resposta da Kraken sem exatamente um par")
    (ticker,) = result.values()  # pyright: ignore[reportUnknownVariableType]
    if not isinstance(ticker, Mapping):
        raise PegFormatError("resposta da Kraken fora do formato")
    ask_l = ticker.get("a")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    bid_l = ticker.get("b")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(ask_l, list) or not isinstance(bid_l, list) or not ask_l or not bid_l:
        raise PegFormatError("resposta da Kraken sem melhor compra e venda")
    ask = _decimal(ask_l[0], "melhor venda na Kraken")  # pyright: ignore[reportUnknownArgumentType]
    bid = _decimal(bid_l[0], "melhor compra na Kraken")  # pyright: ignore[reportUnknownArgumentType]
    if ask < bid:
        raise PegFormatError("livro da Kraken invertido")
    return (bid + ask) / 2


def quotes_from(
    prices: Mapping[str, tuple[Decimal, datetime]],
    usdc_usdt_mid: Decimal | None,
    mid_time: datetime,
    kraken_usd: Decimal | None = None,
) -> list[PegQuote]:
    """The estimates of dollars per USDT that the inputs allow (up to three)."""
    out: list[PegQuote] = []
    if "tether" in prices:
        usd, at = prices["tether"]
        out.append(PegQuote("DefiLlama (preço agregado do USDT)", usd, at))
    if "usd-coin" in prices and usdc_usdt_mid is not None:
        usdc, at = prices["usd-coin"]
        out.append(
            PegQuote(
                "USDC na DefiLlama ÷ USDCUSDT na Binance", usdc / usdc_usdt_mid, min(at, mid_time)
            )
        )
    if kraken_usd is not None:
        out.append(PegQuote("Kraken (USDT/USD, hora da consulta)", kraken_usd, mid_time))
    return out


def assess_peg(
    quotes: Sequence[PegQuote], now: datetime, limit: Decimal, max_age: timedelta = MAX_AGE
) -> PegReport:
    """Worst fresh estimate against ``limit``; half the limit is already "atenção"."""
    fresh = tuple(q for q in quotes if now - q.as_of <= max_age)
    stale = tuple(q for q in quotes if now - q.as_of > max_age)
    if not fresh:
        return PegReport(PegLevel.UNKNOWN, None, None, tuple(quotes), stale)
    worst = max(fresh, key=lambda q: abs(q.usd - 1))
    dev = abs(worst.usd - 1)
    if dev > limit:
        level = PegLevel.BREACH
    elif dev > limit / 2:
        level = PegLevel.WATCH
    else:
        level = PegLevel.OK
    return PegReport(level, worst, dev, tuple(quotes), stale)
