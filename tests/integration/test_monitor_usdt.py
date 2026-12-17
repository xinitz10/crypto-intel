"""`ci monitor usdt`: prints both estimates, logs every check, exit 2 when it must block."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SystemClock
from crypto_intel.interfaces import cli

ROOT = Path(__file__).parents[2]


class FakeLlama:
    def __init__(self, usdt: float, fail: bool = False) -> None:
        self.usdt = usdt
        self.fail = fail

    def current_prices_raw(self, ids: list[str]) -> bytes:
        if self.fail:
            raise ValueError("fora do ar")
        stamp = int(SystemClock().now().timestamp())
        prices = {"tether": self.usdt, "usd-coin": 1.0}
        return json.dumps(
            {"coins": {f"coingecko:{i}": {"price": prices[i], "timestamp": stamp} for i in ids}}
        ).encode()


class FakeBinance:
    def __init__(self, mid: str | None) -> None:
        self.mid = mid

    def book_ticker_raw(self, symbol: str) -> bytes:
        if self.mid is None:
            raise ValueError("fora do ar")
        return json.dumps({"symbol": symbol, "bidPrice": self.mid, "askPrice": self.mid}).encode()


class FakeKraken:
    def __init__(self, mid: str | None) -> None:
        self.mid = mid

    def ticker_raw(self, pair: str) -> bytes:
        if self.mid is None:
            raise ValueError("fora do ar")
        return json.dumps(
            {
                "error": [],
                "result": {"USDTZUSD": {"a": [self.mid, "1", "1"], "b": [self.mid, "1", "1"]}},
            }
        ).encode()


def run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    llama: FakeLlama,
    binance: FakeBinance,
    kraken: FakeKraken | None = None,
) -> tuple[int, str]:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(cli, "DefiLlamaClient", lambda: llama)
    monkeypatch.setattr(cli, "BinanceMarketClient", lambda: binance)
    monkeypatch.setattr(cli, "KrakenClient", lambda: kraken or FakeKraken("0.9990"))
    result = CliRunner().invoke(cli.app, ["monitor", "usdt"])
    return result.exit_code, result.output


def test_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, out = run(tmp_path, monkeypatch, FakeLlama(0.999), FakeBinance("1.0"))
    assert code == 0, out
    assert "Situação: ok" in out and "limite: 2,0%" in out
    assert "USDC na DefiLlama ÷ USDCUSDT na Binance: US$ 1.0000" in out
    lines = (tmp_path / "monitor" / "usdt_peg.jsonl").read_text().splitlines()
    assert json.loads(lines[0])["level"] == "OK"


def test_breach_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # USDC buys 1.05 USDT on Binance: USDT is worth about 0.952 dollar
    code, out = run(tmp_path, monkeypatch, FakeLlama(0.999), FakeBinance("1.05"))
    assert code == 2
    assert "Situação: acima do limite" in out and "nenhuma compra nova" in out


def test_no_source_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, out = run(
        tmp_path, monkeypatch, FakeLlama(1.0, fail=True), FakeBinance(None), FakeKraken(None)
    )
    assert code == 2
    assert "Situação: sem dado" in out
    assert out.count("AVISO:") == 3
    record = json.loads((tmp_path / "monitor" / "usdt_peg.jsonl").read_text())
    assert record["level"] == "UNKNOWN" and len(record["problems"]) == 3


def test_one_source_is_usable_but_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, out = run(tmp_path, monkeypatch, FakeLlama(0.988), FakeBinance(None), FakeKraken(None))
    assert code == 1, out  # usable, but flagged: only one estimate
    assert "Situação: atenção" in out and "AVISO: Binance" in out
    assert "Só uma estimativa valeu" in out


def test_kraken_is_the_third_estimate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, out = run(tmp_path, monkeypatch, FakeLlama(0.999), FakeBinance("1.0"))
    assert code == 0, out
    assert "Kraken (USDT/USD, hora da consulta): US$ 0.9990" in out


def test_kraken_alone_can_show_a_depeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, out = run(tmp_path, monkeypatch, FakeLlama(0.999), FakeBinance("1.0"), FakeKraken("0.95"))
    assert code == 2 and "acima do limite" in out


def test_down_to_defillama_and_kraken_is_still_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out = run(tmp_path, monkeypatch, FakeLlama(0.999), FakeBinance(None))
    assert code == 0, out  # two estimates left
