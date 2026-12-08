import json
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_intel.data.liquidity import EmptyBookError, measure


def test_real_pepe_book(repo_root: Path) -> None:
    # real depth answer for PEPEUSDT (2026-12-08): 100 bids, asks trimmed to 22 levels
    path = repo_root / "tests" / "fixtures" / "binance_api" / "depth_pepeusdt_trimmed.json"
    snap = measure("PEPEUSDT", json.loads(path.read_text()))
    assert snap.best_bid == Decimal("0.00000358")
    assert snap.best_ask == Decimal("0.00000359")
    # one tick (1e-8) on a ~3.585e-6 price is ~27.9 bps: large for a top-15 coin
    assert round(snap.spread_bps, 1) == Decimal("27.9")
    assert not snap.truncated  # the ±1% band fits inside the levels received
    assert snap.depth_1pct == min(snap.depth_bid_1pct, snap.depth_ask_1pct)
    assert snap.depth_1pct > 500_000


def test_truncated_book_is_flagged() -> None:
    depth = {"bids": [["100.00", "1"], ["99.99", "1"]], "asks": [["100.01", "1"]]}
    snap = measure("X", depth)
    assert snap.truncated
    assert snap.spread_bps == Decimal("0.01") / Decimal("100.005") * 10_000


def test_empty_book_fails() -> None:
    with pytest.raises(EmptyBookError):
        measure("X", {"bids": [], "asks": [["1", "1"]]})


def test_real_btc_tick_spread_is_tiny() -> None:
    # BTCUSDT tick is 0.01: one tick on ~90,000 is ~0.0011 bps (shown as "<0.01 bps")
    snap = measure("BTCUSDT", {"bids": [["90000.00", "1"]], "asks": [["90000.01", "1"]]})
    assert snap.spread_bps < Decimal("0.01")
