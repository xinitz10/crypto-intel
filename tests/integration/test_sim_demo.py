"""End-to-end plumbing: bars -> loop -> SimBroker -> Ledger (F2.06)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crypto_intel.core.market import BarInterval
from crypto_intel.data.ingest.live import merge_bars
from crypto_intel.data.normalize.klines import normalize_klines, raw_klines_frame
from crypto_intel.interfaces import cli

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "binance_api"
H1 = BarInterval.H1
START = datetime(2026, 11, 1, tzinfo=UTC)


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def setup_data(root: Path) -> None:
    rows: list[list[object]] = []
    for i in range(30 * 24):
        t = START + i * H1.duration
        price = 90000 + i  # rises 1 USDT per hour
        o, c = str(price), str(price + 1)
        hi, lo = str(price + 5), str(price - 5)
        rows.append(
            [ms(t), o, hi, lo, c, "2.5", ms(t + H1.duration) - 1, "225000", 9, "1", "1", "0"]
        )
    bars = normalize_klines(
        raw_klines_frame(rows),
        source="test",
        instrument_id="BINANCE:BTCUSDT",
        interval=H1,
        ingest_time=START,
    )
    merge_bars(root, "BINANCE:BTCUSDT", H1, bars)
    folder = root / "raw" / "binance_api" / "exchange_info" / "2026" / "12" / "08"
    folder.mkdir(parents=True)
    payload = (FIXTURE / "exchange_info_btc_pepe.json").read_bytes()
    (folder / "20261208T060000Z_all_abcdefabcdef.json").write_bytes(payload)


def test_cli_sim_demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    runner = CliRunner()
    no_rules = runner.invoke(
        cli.app, ["backtest", "sim-demo", "--start", "2026-11", "--end", "2026-11"]
    )
    assert no_rules.exit_code == 1
    assert "sem regras" in no_rules.output
    setup_data(tmp_path)
    result = runner.invoke(
        cli.app, ["backtest", "sim-demo", "--start", "2026-11", "--end", "2026-11"]
    )
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Candles: 720 (BTCUSDT, 1h)" in out
    # decided at the close of the first candle, filled at the open of the next one
    assert (
        "Compra: decidida no fechamento do candle de 2026-11-01 00:00, executada na abertura "
        "do candle seguinte (2026-11-01 01:00)" in out
    )
    assert "(abertura 90.001,00" in out
    assert (
        "Venda : decidida no fechamento do candle de 2026-11-30 21:00, executada na abertura "
        "do candle seguinte (2026-11-30 22:00)" in out
    )
    assert "Execuções no próprio candle da decisão: 0" in out
    assert "Ordens recusadas: 0" in out
    assert "Duas rodadas idênticas e contas fecham: sim" in out
    missing = runner.invoke(
        cli.app, ["backtest", "sim-demo", "--start", "2025-01", "--end", "2025-02"]
    )
    assert missing.exit_code == 1


def test_cli_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    runner = CliRunner()
    assert runner.invoke(cli.app, ["backtest", "size"]).exit_code == 1
    setup_data(tmp_path)
    day = datetime(2026, 11, 30, tzinfo=UTC)
    row = [ms(day), "100000", "100000", "100000", "100000", "1", ms(day) + 86_399_999, "1", 1]
    bars = normalize_klines(
        raw_klines_frame([[*row, "0", "0", "0"]]),
        source="test",
        instrument_id="BINANCE:BTCUSDT",
        interval=BarInterval.D1,
        ingest_time=day,
    )
    merge_bars(tmp_path, "BINANCE:BTCUSDT", BarInterval.D1, bars)
    result = runner.invoke(cli.app, ["backtest", "size", "--equity", "4000", "--stop-pct", "5"])
    assert result.exit_code == 0, result.output
    # 0.25% x 4000 = 10 USDT at risk; stop 5,000 below 100,000 -> 0.002 BTC (200 USDT)
    assert "= 10,00 USDT" in result.output
    assert "Quantidade: 0.002000 (200,00 USDT), limitada pelo risco por operação" in result.output
    assert "Perda se o stop for atingido: 10,00 USDT" in result.output
    assert "custo/risco" in result.output
    tiny = runner.invoke(cli.app, ["backtest", "size", "--equity", "100", "--stop-pct", "20"])
    assert "ATENÇÃO: abaixo do valor mínimo" in tiny.output
    assert "RECUSADO (par/valor mínimo: ordem de " in tiny.output
    near = runner.invoke(cli.app, ["backtest", "size", "--equity", "4000", "--stop-pct", "0.2"])
    assert "ACIMA DO LIMITE" in near.output
    assert "Controle de risco: RECUSADO (custo/risco: " in near.output
    assert "(limite 0,20))" in near.output
    assert near.exit_code == 2
    assert "Controle de risco: APROVADO (0.002000 BTCUSDT)" in result.output
    assert "ACIMA DO LIMITE" not in result.output
    bad = runner.invoke(cli.app, ["backtest", "size", "--stop-pct", "0"])
    assert bad.exit_code == 1


def test_cli_metrics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    runner = CliRunner()
    args = ["backtest", "metrics", "--start", "2026-11", "--end", "2026-11"]
    assert runner.invoke(cli.app, args).exit_code == 1  # no exchange rules yet
    empty = runner.invoke(cli.app, ["research", "registry"])
    assert "Registro vazio" in empty.output
    setup_data(tmp_path)
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Período: 2026-11-01 01:00 a 2026-12-01 00:00 UTC (30,0 dias)" in out
    assert "ATENÇÃO: só 1 trade(s)" in out
    assert "(sem stop definido, não dá para medir em R)" in out
    assert "(mês em branco = fora do período dos dados)" in out
    assert "Beta ao BTCUSDT: " in out
    assert "Trades fechados: 1   Taxa de acerto: 100,0%" in out
    assert "Retorno por mês (%):" in out
    # bought at the open of 01:00 (90,001), sold at the open of 11-30 22:00 (90,718)
    assert (
        "Abertura do candle da compra 90.001,00 -> abertura do candle da venda 90.718,00: 0,8%"
        in out
    )
    assert "Queda máxima do preço no período: 0,0%" in out
    assert "Relatório: " in out
    pages = list((tmp_path / "reports" / "backtests").glob("*.html"))
    assert len(pages) == 1
    html = pages[0].read_text(encoding="utf-8")
    assert "Impressão digital" in html
    assert "Dados (data_hash)" in html
    # same data, config and code -> same run id
    again = runner.invoke(cli.app, args)
    assert again.output.splitlines()[-1] == out.splitlines()[-1]
    assert "Registro de experimentos: tentativa nº 1 de 'comprar-e-segurar'" in out
    quiet = runner.invoke(cli.app, [*args, "--no-report"])
    assert "Relatório" not in quiet.output
    assert "tentativa nº 1 " in quiet.output  # same run: still one attempt
    other = runner.invoke(cli.app, [*args, "--benchmark", "ETHUSDT"])
    assert other.exit_code == 1
    assert "sem candles de 1h de BINANCE:ETHUSDT" in other.output
    assert "(nenhum dado guardado)" in other.output
    assert "também foi registrada: tentativa nº 2" in other.output
    listing = runner.invoke(cli.app, ["research", "registry"])
    assert listing.exit_code == 0, listing.output
    assert "Total de execuções registradas: 4 (registro íntegro)" in listing.output
    assert "falhou" in listing.output  # the failed run is registered too
    assert "ok (rep.)" in listing.output
    assert "Tentativas distintas de 'comprar-e-segurar': 2" in listing.output
    registry = tmp_path / "research" / "registry.jsonl"
    registry.write_text(registry.read_text(encoding="utf-8").splitlines()[1] + "\n")
    broken = runner.invoke(cli.app, ["research", "registry"])
    assert broken.exit_code == 2
    assert "apagada" in broken.output
