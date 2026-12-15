"""Spot pair -> USDT perpetual by exact name, packs included (1000PEPEUSDT)."""

from decimal import Decimal

from crypto_intel.data.connectors.binance_futures import PerpContract, match_perpetuals

# contract names as listed by /fapi/v1/exchangeInfo on 2026-12-15 (trimmed)
LISTED = {
    "BTCUSDT",
    "1INCHUSDT",
    "1000PEPEUSDT",
    "1000SHIBUSDT",
    "1MBABYDOGEUSDT",
    "1000000MOGUSDT",
    "0GUSDT",
}


def test_same_name_wins() -> None:
    got = match_perpetuals(["BTCUSDT", "1INCHUSDT", "0GUSDT"], LISTED)
    assert got["BTCUSDT"] == PerpContract("BTCUSDT", "BTCUSDT", Decimal(1))
    assert got["1INCHUSDT"].symbol == "1INCHUSDT"  # a coin that starts with a digit
    assert got["0GUSDT"].multiplier == 1


def test_packs_of_a_thousand_and_a_million() -> None:
    got = match_perpetuals(["PEPEUSDT", "SHIBUSDT", "BABYDOGEUSDT", "MOGUSDT"], LISTED)
    assert got["PEPEUSDT"] == PerpContract("PEPEUSDT", "1000PEPEUSDT", Decimal(1000))
    assert got["SHIBUSDT"].symbol == "1000SHIBUSDT"
    assert got["BABYDOGEUSDT"] == PerpContract("BABYDOGEUSDT", "1MBABYDOGEUSDT", Decimal(10**6))
    assert got["MOGUSDT"].multiplier == Decimal(10**6)


def test_no_contract_and_odd_names_are_left_out() -> None:
    assert match_perpetuals(["SOLUSDT", "USDT", "PEPEBTC", "INCHUSDT"], LISTED) == {}
