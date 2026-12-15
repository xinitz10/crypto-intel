"""Short-history recorder (F1.12) against fake Binance spot and futures APIs (no network)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl
import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.data.connectors.binance_futures import BinanceFuturesClient
from crypto_intel.data.connectors.binance_market import BinanceBannedError, BinanceMarketClient
from crypto_intel.data.ingest.short_history import (
    MINUTE,
    PUBLISH_LAG,
    RecorderStats,
    ShortHistoryRecorder,
    backfill_periods,
    coverage,
    live_dir,
    next_slot,
    run_recorder,
    slots,
)

from .test_binance_market import FIXTURES, btc_book

START = datetime(2026, 12, 10, 10, 0, 30, tzinfo=UTC)
PERIOD_MS = 300_000


def spot_api(clock: SimulatedClock, fail_at: set[datetime]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/exchangeInfo":
            return httpx.Response(
                200, content=(FIXTURES / "exchange_info_btc_pepe.json").read_bytes()
            )
        symbol = request.url.params["symbol"]
        if symbol == "ETHUSDT" and clock.now() in fail_at:
            return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
        return httpx.Response(200, json=btc_book(int(request.url.params["limit"])))

    return httpx.MockTransport(handler)


def futures_api(clock: SimulatedClock, extra: tuple[str, ...] = ()) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        now_ms = int(clock.now().timestamp() * 1000)
        period = now_ms - now_ms % PERIOD_MS - PERIOD_MS
        path, params = request.url.path, request.url.params
        if path == "/fapi/v1/exchangeInfo":
            symbols = [
                {
                    "symbol": "BTCUSDT",
                    "contractType": "PERPETUAL",
                    "quoteAsset": "USDT",
                    "status": "TRADING",
                },
                {
                    "symbol": "ETHUSDT",
                    "contractType": "PERPETUAL",
                    "quoteAsset": "USDT",
                    "status": "TRADING",
                },
                {
                    "symbol": "OLDUSDT",
                    "contractType": "PERPETUAL",
                    "quoteAsset": "USDT",
                    "status": "SETTLING",
                },
                *(
                    {
                        "symbol": s,
                        "contractType": "PERPETUAL",
                        "quoteAsset": "USDT",
                        "status": "TRADING",
                    }
                    for s in extra
                ),
            ]
            return httpx.Response(200, json={"symbols": symbols})
        if path == "/fapi/v1/premiumIndex":
            items = [
                {
                    "symbol": s,
                    "markPrice": "100.5",
                    "indexPrice": "100.0",
                    "lastFundingRate": "0.0001",
                    "nextFundingTime": now_ms,
                    "time": now_ms,
                }
                for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT", *extra)
            ]
            return httpx.Response(200, json=items)
        if path == "/fapi/v1/openInterest":
            return httpx.Response(
                200, json={"symbol": params["symbol"], "openInterest": "10.5", "time": now_ms}
            )
        if path == "/futures/data/takerlongshortRatio":
            return httpx.Response(
                200,
                json=[{"buySellRatio": "1.2", "buyVol": "6", "sellVol": "5", "timestamp": period}],
            )
        if path == "/futures/data/globalLongShortAccountRatio":
            return httpx.Response(
                200,
                json=[
                    {
                        "symbol": params["symbol"],
                        "longShortRatio": "2",
                        "longAccount": "0.66",
                        "shortAccount": "0.33",
                        "timestamp": period,
                    }
                ],
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def recorder(
    root: Path, clock: SimulatedClock, fail_at: set[datetime], extra: tuple[str, ...] = ()
) -> ShortHistoryRecorder:
    spot = BinanceMarketClient(
        client=httpx.Client(transport=spot_api(clock, fail_at)),
        base_url="https://api.test",
        backoff_seconds=0,
        max_retries=0,
    )
    futures = BinanceFuturesClient(
        client=httpx.Client(transport=futures_api(clock, extra)),
        base_url="https://fapi.test",
        backoff_seconds=0,
    )
    return ShortHistoryRecorder(
        spot,
        futures,
        clock,
        ["BTCUSDT", "ETHUSDT", "PEPEUSDT"],
        root=root,
        flush_every=timedelta(minutes=10),
    )


def sleeper(clock: SimulatedClock) -> Callable[[float], None]:
    def sleep(seconds: float) -> None:
        clock.advance_to(clock.now() + timedelta(seconds=seconds))

    return sleep


def test_records_every_dataset_on_schedule(tmp_path: Path) -> None:
    clock = SimulatedClock(START)
    failure = datetime(2026, 12, 10, 10, 7, tzinfo=UTC)
    rec = recorder(tmp_path, clock, {failure})
    stats = run_recorder(rec, timedelta(minutes=30), sleep=sleeper(clock))
    assert rec.perpetuals == ["BTCUSDT", "ETHUSDT"]  # PEPE has no future
    assert stats.cycles == 30  # 10:01 .. 10:30
    assert stats.ok["depth"] == 30 * 3 - 1 and stats.failed["depth"] == 1
    assert stats.ok["mark"] == 30 * 2  # SOL is ignored: not in our universe
    assert stats.ok["oi"] == stats.ok["taker"] == stats.ok["ls"] == 6 * 2  # :05 .. :30
    assert stats.rules_snapshots == 1
    assert stats.errors == ["depth ETHUSDT: HTTP 400"]

    depth = pl.concat([pl.read_parquet(f) for f in live_dir(tmp_path, "depth").rglob("*.parquet")])
    assert depth.height == (30 * 3 - 1) * 40  # 20 bids + 20 asks per snapshot
    assert set(depth["side"]) == {"bid", "ask"} and depth["level"].max() == 19
    mark = pl.concat([pl.read_parquet(f) for f in live_dir(tmp_path, "mark").rglob("*.parquet")])
    assert mark["basis_bps"].round(6).unique().to_list() == [50.0]
    assert str(mark["available_time"].dtype) == "Datetime(time_unit='us', time_zone='UTC')"

    raw = sorted((tmp_path / "raw" / "binance_api" / "live" / "depth").rglob("*.jsonl"))
    assert len(raw) == 30
    first = json.loads(raw[0].read_text(encoding="utf-8").splitlines()[0])
    assert first["symbol"] == "BTCUSDT" and len(first["body"]["bids"]) == 20

    end = datetime(2026, 12, 10, 10, 31, tzinfo=UTC)
    cov = {c.dataset: c for c in coverage(tmp_path, end - timedelta(minutes=30), end, 3, 2)}
    assert cov["depth"].expected == 90 and cov["depth"].found == 89
    assert cov["mark"].ratio == 1.0
    assert cov["oi"].expected == 12 and cov["oi"].found == 12
    # taker/ls counted by period, up to 10 minutes before the end (publication lag)
    assert cov["taker"].expected == 8 and cov["taker"].found == 8 and cov["ls"].found == 8


def test_banned_ip_stops_and_keeps_what_was_recorded(tmp_path: Path) -> None:
    clock = SimulatedClock(START)
    rec = recorder(tmp_path, clock, set())
    rec.setup()
    rec.tick(next_slot(clock.now()))
    rec.spot = BinanceMarketClient(
        client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(418))),
        base_url="https://api.test",
    )
    with pytest.raises(BinanceBannedError):
        run_recorder(rec, timedelta(minutes=5), sleep=sleeper(clock))
    assert list(live_dir(tmp_path, "depth").rglob("*.parquet"))  # flushed on the way out


def test_coverage_without_data(tmp_path: Path) -> None:
    end = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    cov = coverage(tmp_path, end - timedelta(hours=1), end, 2, 1)
    assert [(c.dataset, c.expected, c.found) for c in cov] == [
        ("depth", 120, 0),
        ("mark", 60, 0),
        ("oi", 12, 0),
        ("taker", 10, 0),
        ("ls", 10, 0),
    ]
    assert cov[0].ratio == 0.0


def test_slots_count_aligned_minutes_in_unaligned_windows() -> None:
    t = datetime(2026, 12, 10, 2, 10, 30, tzinfo=UTC)
    assert slots(t, t + timedelta(minutes=10), 5) == 2  # 02:15, 02:20
    assert slots(t.replace(second=0), t.replace(second=0) + timedelta(minutes=10), 5) == 2
    assert slots(t, t, 5) == 0 and slots(t, t - MINUTE, 1) == 0
    # oi and taker/ls use the same rule: same window -> same expected count
    end = datetime(2026, 12, 11, 11, 18, tzinfo=UTC)
    start = datetime(2026, 12, 10, 2, 10, tzinfo=UTC)
    cov = {c.dataset: c.expected for c in coverage(Path("/nonexistent"), start, end, 1, 1)}
    assert cov["oi"] == slots(start, end, 5)
    assert cov["taker"] == cov["ls"] == slots(start, end - PUBLISH_LAG, 5)


def test_cli_snapshots_and_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.data.ingest.universe import save_universe  # noqa: PLC0415
    from crypto_intel.interfaces import cli  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    run = CliRunner()
    assert "ci universe build" in run.invoke(cli.app, ["live", "snapshots"]).output
    month = datetime(2026, 12, 1, tzinfo=UTC)
    history = pl.DataFrame(
        {
            "rebalance_time": [month] * 3,
            "available_time": [month] * 3,
            "rank": [1, 2, 3],
            "instrument_id": ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT", "BINANCE:PEPEUSDT"],
            "adv_usdt": [1e9, 5e8, 4e7],
            "history_days": [1600, 1600, 1300],
        },
        schema={
            "rebalance_time": pl.Datetime("us", "UTC"),
            "available_time": pl.Datetime("us", "UTC"),
            "rank": pl.Int64(),
            "instrument_id": pl.String(),
            "adv_usdt": pl.Float64(),
            "history_days": pl.Int64(),
        },
    )
    save_universe(history, [], tmp_path)
    clock = SimulatedClock(START)
    fake = recorder(tmp_path, clock, set())
    monkeypatch.setattr(cli, "BinanceMarketClient", lambda: fake.spot)
    monkeypatch.setattr(cli, "BinanceFuturesClient", lambda: fake.futures)
    monkeypatch.setattr(cli, "SystemClock", lambda: clock)

    def fast_run(rec: ShortHistoryRecorder, dur: timedelta | None) -> RecorderStats:
        return run_recorder(rec, dur, sleep=sleeper(clock))

    monkeypatch.setattr(cli, "run_recorder", fast_run)
    empty = run.invoke(cli.app, ["live", "status"])
    assert empty.exit_code == 1 and "Nada gravado ainda" in empty.output
    out = run.invoke(cli.app, ["live", "snapshots", "--minutes", "60"])
    assert out.exit_code == 0, out.output
    assert "Gravando livro de ofertas e futuros de 3 moedas por 60 min" in out.output
    assert "Moedas com contrato perpétuo: 2 de 3" in out.output
    assert "sem futuro (só livro de ofertas): PEPEUSDT" in out.output
    assert "livro de ofertas (spot): 180 ok, 0 falhas" in out.output

    status = run.invoke(cli.app, ["live", "status", "--horas", "1", "--ate", "2026-12-10T11:01"])
    assert status.exit_code == 0, status.output
    assert (
        "Janela: 2026-12-10 10:01 a 2026-12-10 11:01 UTC (60 min); 3 moedas, 2 com futuro"
        in status.output
    )
    assert "livro de ofertas (spot): 180 de 180 (100,0%) ok" in status.output
    assert "Resultado: tudo completo." in status.output
    late = run.invoke(cli.app, ["live", "status", "--horas", "1", "--ate", "2026-12-10T11:30"])
    assert "Dados salvos até 2026-12-10 11:00 UTC" in late.output and late.exit_code == 0
    fill = run.invoke(cli.app, ["live", "backfill", "--horas", "1"])
    assert fill.exit_code == 0, fill.output
    assert "2 moedas:" in fill.output and "períodos que faltavam foram buscados" in fill.output
    after_fill = run.invoke(
        cli.app, ["live", "status", "--horas", "1", "--ate", "2026-12-10T11:30"]
    )
    assert "Dados salvos até 2026-12-10 11:00 UTC" in after_fill.output  # backfill ignored
    early = run.invoke(cli.app, ["live", "status", "--horas", "2", "--ate", "2026-12-10T11:01"])
    assert early.exit_code == 0, early.output
    assert "A gravação começou em 2026-12-10 10:01 UTC" in early.output
    assert "(60 min)" in early.output  # the window shrinks to the recording
    first_depth = sorted(live_dir(tmp_path, "depth").rglob("*.parquet"))[0]
    first_depth.unlink()  # lose the first saved block of order books
    gap = run.invoke(cli.app, ["live", "status", "--horas", "1", "--ate", "2026-12-10T11:01"])
    assert gap.exit_code == 1 and "FALTANDO" in gap.output and "há buracos" in gap.output
    assert "Trechos sem gravação" in gap.output and "2026-12-10 10:01 a" in gap.output
    since = run.invoke(
        cli.app,
        [
            "live",
            "status",
            "--horas",
            "1",
            "--ate",
            "2026-12-10T11:01",
            "--desde",
            "2026-12-10T10:31",
        ],
    )
    assert "Janela: 2026-12-10 10:31 a 2026-12-10 11:01 UTC (30 min)" in since.output
    assert "livro de ofertas, preço de marcação e contratos em aberto, não" in gap.output


def test_late_publication_is_caught_up_and_backfill_fills_gaps(tmp_path: Path) -> None:
    clock = SimulatedClock(START)
    lag = {"periods": 2}  # Binance answers with the period before the one just closed

    def handler(request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, request.url.params
        if path == "/fapi/v1/exchangeInfo":
            sym = {
                "symbol": "BTCUSDT",
                "contractType": "PERPETUAL",
                "quoteAsset": "USDT",
                "status": "TRADING",
            }
            return httpx.Response(200, json={"symbols": [sym]})
        if path == "/fapi/v1/premiumIndex":
            return httpx.Response(200, json=[])
        if path == "/fapi/v1/openInterest":
            return httpx.Response(200, json={"openInterest": "1", "time": 0})
        now_ms = int(clock.now().timestamp() * 1000)
        if "startTime" in params:
            first, last = int(params["startTime"]), int(params["endTime"])
            stamps = list(range(first - first % PERIOD_MS, last, PERIOD_MS))
        else:
            newest = now_ms - now_ms % PERIOD_MS - lag["periods"] * PERIOD_MS
            stamps = [newest - k * PERIOD_MS for k in (2, 1, 0)][-int(params["limit"]) :]
        item = (
            {"buySellRatio": "1", "buyVol": "1", "sellVol": "1"}
            if "taker" in path
            else {"longShortRatio": "1", "longAccount": "0.5", "shortAccount": "0.5"}
        )
        return httpx.Response(200, json=[{**item, "timestamp": t} for t in stamps])

    rec = recorder(tmp_path, clock, set())
    rec.symbols = ["BTCUSDT"]
    rec.futures = BinanceFuturesClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)), base_url="https://fapi.test"
    )
    run_recorder(rec, timedelta(minutes=30), sleep=sleeper(clock))
    taker = pl.concat([pl.read_parquet(f) for f in live_dir(tmp_path, "taker").rglob("*.parquet")])
    assert taker.select("symbol", "period_time").is_unique().all()  # no repeated period
    assert taker.height == 6 + 2  # 6 polls; the first one also brought 2 older periods

    end = datetime(2026, 12, 10, 10, 31, tzinfo=UTC)
    start = end - timedelta(hours=2)
    before = {c.dataset: c for c in coverage(tmp_path, start, end, 1, 1)}
    assert before["taker"].ratio < 0.99
    added = backfill_periods(rec.futures, clock, ["BTCUSDT"], start, end, root=tmp_path)
    assert added["taker"] > 0 and added["ls"] == added["taker"]
    after = {c.dataset: c for c in coverage(tmp_path, start, end, 1, 1)}
    assert after["taker"].ratio == 1.0 and after["ls"].ratio == 1.0
    again = backfill_periods(rec.futures, clock, ["BTCUSDT"], start, end, root=tmp_path)
    assert again == {"taker": 0, "ls": 0}  # nothing missing: nothing written


def test_slow_cycle_counts_skipped_minutes(tmp_path: Path) -> None:
    clock = SimulatedClock(START)
    rec = recorder(tmp_path, clock, set())
    real_tick = rec.tick
    slow = datetime(2026, 12, 10, 10, 5, tzinfo=UTC)

    def tick(slot: datetime) -> None:
        real_tick(slot)
        if slot == slow:  # this cycle takes 2,5 minutes: 10:06 and 10:07 get no cycle
            clock.advance_to(clock.now() + timedelta(seconds=150))

    rec.tick = tick  # type: ignore[method-assign]
    stats = run_recorder(rec, timedelta(minutes=10), sleep=sleeper(clock))
    assert stats.skipped == 2
    assert stats.cycles + stats.skipped == 10


def test_pepe_is_recorded_through_its_1000_pack_contract(tmp_path: Path) -> None:
    clock = SimulatedClock(START)
    rec = recorder(tmp_path, clock, set(), extra=("1000PEPEUSDT",))
    stats = run_recorder(rec, timedelta(minutes=10), sleep=sleeper(clock))
    assert rec.perpetuals == ["BTCUSDT", "ETHUSDT", "1000PEPEUSDT"]
    assert rec.contracts["PEPEUSDT"].multiplier == 1000
    assert stats.ok["mark"] == 10 * 3 and stats.ok["oi"] == 2 * 3 and not stats.errors
    oi = pl.concat([pl.read_parquet(f) for f in live_dir(tmp_path, "oi").rglob("*.parquet")])
    assert "1000PEPEUSDT" in set(oi["symbol"])  # rows keep the contract's own name


def test_cli_shows_the_pack_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.data.ingest.universe import save_universe  # noqa: PLC0415
    from crypto_intel.interfaces import cli  # noqa: PLC0415

    run = CliRunner()
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    month = datetime(2026, 12, 1, tzinfo=UTC)
    history = pl.DataFrame(
        {
            "rebalance_time": [month] * 3,
            "available_time": [month] * 3,
            "rank": [1, 2, 3],
            "instrument_id": ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT", "BINANCE:PEPEUSDT"],
            "adv_usdt": [1e9, 5e8, 4e7],
            "history_days": [1600, 1600, 1300],
        },
        schema={
            "rebalance_time": pl.Datetime("us", "UTC"),
            "available_time": pl.Datetime("us", "UTC"),
            "rank": pl.Int64(),
            "instrument_id": pl.String(),
            "adv_usdt": pl.Float64(),
            "history_days": pl.Int64(),
        },
    )
    save_universe(history, [], tmp_path)
    clock = SimulatedClock(START)
    fake = recorder(tmp_path, clock, set(), extra=("1000PEPEUSDT",))
    monkeypatch.setattr(cli, "BinanceMarketClient", lambda: fake.spot)
    monkeypatch.setattr(cli, "BinanceFuturesClient", lambda: fake.futures)
    monkeypatch.setattr(cli, "SystemClock", lambda: clock)

    def fast_run(rec: ShortHistoryRecorder, dur: timedelta | None) -> RecorderStats:
        return run_recorder(rec, dur, sleep=sleeper(clock))

    monkeypatch.setattr(cli, "run_recorder", fast_run)
    out = run.invoke(cli.app, ["live", "snapshots", "--minutes", "10"])
    assert out.exit_code == 0, out.output
    assert "Moedas com contrato perpétuo: 3 de 3" in out.output
    assert "PEPEUSDT no futuro é 1000PEPEUSDT (1 unidade = 1.000 PEPE)" in out.output
    assert "sem futuro" not in out.output
