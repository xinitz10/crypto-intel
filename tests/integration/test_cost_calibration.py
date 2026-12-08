"""Cost calibration against stored order books (F2.05)."""

import json
import shutil
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.data.cost_calibration import calibrate, latest_depth_files
from crypto_intel.data.liquidity import EmptyBookError, walk_book
from crypto_intel.interfaces import cli

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "binance_api"
PEPE = FIXTURES / "depth_pepeusdt_trimmed.json"
CLOCK = SimulatedClock(datetime(2026, 12, 8, 13, 0, tzinfo=UTC))


def thin_book() -> dict[str, list[list[str]]]:
    return {
        "bids": [["99.0", "10"]],
        "asks": [["101.0", "1"], ["102.0", "1"], ["103.0", "100"]],
    }


def test_walk_book_by_hand() -> None:
    walk = walk_book(thin_book(), Decimal(203))  # takes the first two levels exactly
    assert walk.mid == Decimal(100)
    assert walk.average_price == Decimal(203) / 2
    assert walk.cost_fraction == Decimal("0.015")
    assert walk_book(thin_book(), Decimal(1_000_000)).cost_fraction is None  # ran out
    with pytest.raises(EmptyBookError):
        walk_book({"bids": [], "asks": [["1", "1"]]}, Decimal(1))


def test_walk_real_pepe_book() -> None:
    walk = walk_book(json.loads(PEPE.read_bytes()), Decimal(20_000))
    # 20k USDT fits in the best ask (~155k USDT): pays exactly half the one-tick spread
    assert walk.average_price == Decimal("0.00000359")
    assert walk.cost_fraction is not None
    assert round(walk.cost_fraction * 10_000, 2) == Decimal("13.95")


def place(root: Path, name: str, payload: bytes) -> None:
    folder = root / "raw" / "binance_api" / "depth" / "2026" / "12" / "08"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(payload)


def test_calibration_report(tmp_path: Path) -> None:
    place(tmp_path, "20261208T053000Z_PEPEUSDT_100_aaaaaaaaaaaa.json", PEPE.read_bytes())
    thin = json.dumps(thin_book()).encode()
    place(tmp_path, "20261208T050000Z_THINUSDT_100_bbbbbbbbbbbb.json", thin)
    place(tmp_path, "20261208T050000Z_THINUSDT_1000_cccccccccccc.json", thin)
    place(tmp_path, "20261207T050000Z_THINUSDT_5000_dddddddddddd.json", b"{}")  # older
    place(tmp_path, "notes.json", b"{}")
    old_name = "20261208T040000Z_OLDUSDT_100.json"  # written before names carried a hash
    place(tmp_path, old_name, thin)
    files = latest_depth_files(tmp_path)
    assert sorted(files) == ["OLDUSDT", "PEPEUSDT", "THINUSDT"]
    assert files["THINUSDT"].name.startswith("20261208T050000Z_THINUSDT_1000")

    report = calibrate(CLOCK, root=tmp_path)
    assert report.path is not None
    assert report.path.name == "2026-12-08_calibracao.md"
    pepe = report.table.filter(report.table["symbol"] == "PEPEUSDT")
    assert pepe.height == 5
    small = pepe.row(0, named=True)
    assert small["real_bps"] == pytest.approx(13.95, abs=0.01)
    assert small["ratio"] is not None and small["ratio"] <= 1.0  # model never cheaper here
    assert all(r is None or r <= 1.0 for r in report.table["ratio"].to_list())
    text = report.path.read_text(encoding="utf-8")
    assert "| THINUSDT |" in text and "livro lido insuficiente" in text
    assert "20.000" in text  # pt-BR thousands
    assert calibrate(CLOCK, root=tmp_path / "empty").path is None


def test_cli_costs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo_root: Path) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(repo_root)
    runner = CliRunner()
    empty = runner.invoke(cli.app, ["backtest", "costs"])
    assert empty.exit_code == 1
    assert "taker 0,075%" in empty.output
    # 1000 USDT round trip with default (pessimistic) spread/depth: 2 x (0.75 + 0.5 + 0.1)
    # 2 x (0.75 fee + 0.50 half spread + 0.2828 slippage) = 3.07
    assert "custo 3,07 USDT para um risco de 50,00 USDT (custo/risco 0,06" in empty.output
    shutil.copytree(FIXTURES, tmp_path / "unused")  # unrelated files are ignored
    place(tmp_path, "20261208T053000Z_PEPEUSDT_100_aaaaaaaaaaaa.json", PEPE.read_bytes())
    result = runner.invoke(cli.app, ["backtest", "costs"])
    assert result.exit_code == 0, result.output
    assert "PEPEUSDT" in result.output
    assert "13,95" in result.output
    assert "Relatório completo:" in result.output
