"""Live recorder and gap repair against a fake WebSocket and a fake REST API (no network)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any

import httpx
import polars as pl
import pytest
import websockets
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.market import BarInterval
from crypto_intel.data.connectors.binance_market import BinanceMarketClient
from crypto_intel.data.ingest.binance_vision import load_bars
from crypto_intel.data.ingest.live import (
    LiveRecorder,
    LiveStats,
    merge_bars,
    missing_open_times,
    repair_gaps,
    run_live,
    stream_url,
)
from crypto_intel.data.ingest.universe import save_universe
from crypto_intel.data.normalize.klines import normalize_klines, raw_klines_frame
from crypto_intel.interfaces import cli

M1 = BarInterval.M1
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
INST = "BINANCE:BTCUSDT"


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def rest_row(open_time: datetime, close: float = 90000.0) -> list[object]:
    """One REST kline row in the documented 12-field order."""
    end = ms(open_time + M1.duration) - 1
    p = f"{close:.2f}"
    return [ms(open_time), p, p, p, p, "1.0", end, "90000.0", 10, "0.5", "45000.0", "0"]


def ws_message(open_time: datetime, *, closed: bool, symbol: str = "BTCUSDT") -> str:
    k = {
        "t": ms(open_time),
        "T": ms(open_time + M1.duration) - 1,
        "s": symbol,
        "i": "1m",
        "o": "90000.00",
        "c": "90010.00",
        "h": "90020.00",
        "l": "89990.00",
        "v": "1.5",
        "n": 42,
        "x": closed,
        "q": "135000.0",
        "V": "0.7",
        "Q": "63000.0",
    }
    data = {"e": "kline", "E": ms(open_time) + 59_000, "s": symbol, "k": k}
    return json.dumps({"stream": f"{symbol.lower()}@kline_1m", "data": data})


def bars_for(times: list[datetime], close: float = 1.0) -> pl.DataFrame:
    return normalize_klines(
        raw_klines_frame([rest_row(t, close) for t in times]),
        source="test",
        instrument_id=INST,
        interval=M1,
        ingest_time=T0,
    )


def fake_rest(calls: list[dict[str, str]], now: datetime) -> BinanceMarketClient:
    """Serves every 1m candle in [startTime, endTime], including the one still open."""

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append(params)
        start = int(params["startTime"])
        end = int(params["endTime"])
        limit = int(params["limit"])
        rows: list[list[object]] = []
        t = datetime.fromtimestamp(start / 1000, tz=UTC)
        while ms(t) <= end and t <= now and len(rows) < limit:
            rows.append(rest_row(t))
            t += M1.duration
        return httpx.Response(200, json=rows)

    return BinanceMarketClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        base_url="https://api.test",
        backoff_seconds=0,
    )


def test_merge_bars_keeps_existing_candles(tmp_path: Path) -> None:
    first = bars_for([T0, T0 + M1.duration], close=1.0)
    assert merge_bars(tmp_path, INST, M1, first) == 2
    overlap = bars_for([T0 + M1.duration, T0 + 2 * M1.duration], close=2.0)
    assert merge_bars(tmp_path, INST, M1, overlap) == 1
    assert merge_bars(tmp_path, INST, M1, overlap) == 0
    stored = load_bars(INST, M1, tmp_path)
    assert stored["close"].to_list() == [1.0, 1.0, 2.0]  # the existing candle won


def test_merge_bars_splits_by_month(tmp_path: Path) -> None:
    end_of_month = datetime(2026, 11, 30, 23, 59, tzinfo=UTC)
    merge_bars(tmp_path, INST, M1, bars_for([end_of_month, end_of_month + M1.duration]))
    folder = tmp_path / "normalized" / "bars" / "BINANCE_BTCUSDT" / "1m"
    assert sorted(p.name for p in folder.glob("*.parquet")) == [
        "2026-11.parquet",
        "2026-12.parquet",
    ]


def test_missing_open_times() -> None:
    have = bars_for([T0, T0 + 2 * M1.duration])
    missing = missing_open_times(have, M1, T0, T0 + 3 * M1.duration)
    assert missing == [T0 + M1.duration, T0 + 3 * M1.duration]
    assert missing_open_times(have.clear(), M1, T0, T0) == [T0]


def test_repair_gaps_fetches_only_closed_missing_candles(tmp_path: Path) -> None:
    now = T0 + timedelta(minutes=10, seconds=30)
    clock = SimulatedClock(now)
    merge_bars(tmp_path, INST, M1, bars_for([T0 + timedelta(minutes=m) for m in (0, 1, 2, 5)]))
    calls: list[dict[str, str]] = []
    added = repair_gaps(
        fake_rest(calls, now),
        clock,
        "BTCUSDT",
        interval=M1,
        lookback=timedelta(minutes=10, seconds=30),
        root=tmp_path,
    )
    # closed candles are 12:00..12:09; stored 0,1,2,5 -> missing 3,4,6,7,8,9
    assert added == 6
    stored = load_bars(INST, M1, tmp_path)
    assert stored.height == 10
    assert stored["open_time"].max() == T0 + timedelta(minutes=9)  # 12:10 is still open
    assert calls[0]["startTime"] == str(ms(T0 + timedelta(minutes=3)))
    assert len(list((tmp_path / "raw" / "binance_api").rglob("*.json"))) == 1
    # nothing missing any more: no new request
    assert (
        repair_gaps(
            fake_rest(calls, now),
            clock,
            "BTCUSDT",
            interval=M1,
            lookback=timedelta(minutes=10),
            root=tmp_path,
        )
        == 0
    )
    assert len(calls) == 1


def test_repair_gaps_pages_through_long_gaps(tmp_path: Path) -> None:
    now = T0 + timedelta(days=1)
    calls: list[dict[str, str]] = []
    added = repair_gaps(
        fake_rest(calls, now),
        SimulatedClock(now),
        "BTCUSDT",
        interval=M1,
        lookback=timedelta(days=1),
        root=tmp_path,
    )
    assert added == 1440
    assert len(calls) == 2  # 1000 + 440 rows


def test_recorder_keeps_only_closed_candles(tmp_path: Path) -> None:
    received = T0 + timedelta(minutes=1, seconds=5)
    clock = SimulatedClock(received)
    recorder = LiveRecorder(M1, clock, tmp_path)
    recorder.handle(ws_message(T0, closed=False))
    recorder.handle(json.dumps({"result": None, "id": 1}))
    assert not recorder.pending
    recorder.handle(ws_message(T0, closed=True))
    assert recorder.flush() == 1
    stored = load_bars(INST, M1, tmp_path)
    assert stored["close"].to_list() == [90010.0]
    assert stored["trades"].to_list() == [42]
    # point-in-time: known when it actually arrived (later than close + latency)
    assert stored["available_time"].to_list() == [received]
    assert stored["source"].to_list() == ["binance_ws"]
    raw = list((tmp_path / "raw" / "binance_ws").rglob("*.json"))
    assert len(raw) == 1
    assert len(raw[0].read_text().splitlines()) == 1  # only the closed candle is stored raw
    assert recorder.flush() == 0


def test_stream_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI_BINANCE_WS_URL", raising=False)
    url = stream_url(["BTCUSDT", "ETHUSDT"], BarInterval.H1)
    assert url == (
        "wss://data-stream.binance.vision/stream?streams=btcusdt@kline_1h/ethusdt@kline_1h"
    )
    assert stream_url(["BTCUSDT"], M1, "wss://x/").startswith("wss://x/stream?")


Step = tuple[datetime, "str | BaseException"]


class FakeSocket:
    """Plays a script of (clock time, message or error); then the duration runs out."""

    def __init__(self, script: list[Step], clock: SimulatedClock, end: datetime) -> None:
        self.script = script
        self.clock = clock
        self.end = end

    async def recv(self) -> str:
        await asyncio.sleep(0)
        if not self.script:
            self.clock.advance_to(self.end)
            raise TimeoutError
        when, item = self.script.pop(0)
        self.clock.advance_to(when)
        if isinstance(item, BaseException):
            raise item
        return item

    async def __aenter__(self) -> FakeSocket:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


def test_run_live_reconnects_and_repairs(tmp_path: Path) -> None:
    start = T0 + timedelta(seconds=5)
    end = start + timedelta(minutes=10)
    clock = SimulatedClock(start)
    calls: list[dict[str, str]] = []
    urls: list[str] = []
    rest = fake_rest(calls, end)
    sessions: list[list[Step]] = [
        [
            (start + timedelta(seconds=2), ws_message(T0, closed=False)),
            (T0 + timedelta(minutes=3, seconds=10), websockets.ConnectionClosed(None, None)),
        ],
        [
            (
                T0 + timedelta(minutes=4, seconds=1),
                ws_message(T0 + timedelta(minutes=3), closed=True),
            ),
        ],
    ]

    def connect(url: str) -> FakeSocket:
        urls.append(url)
        return FakeSocket(sessions.pop(0), clock, end)

    stats = asyncio.run(
        run_live(
            ["BTCUSDT"],
            interval=M1,
            client=rest,
            clock=clock,
            duration=timedelta(minutes=10),
            lookback=timedelta(minutes=5),
            root=tmp_path,
            connect=connect,
            max_backoff_seconds=0,
        )
    )
    assert stats.connections == 2
    assert len(stats.errors) == 1
    assert stats.errors[0].startswith("ConnectionClosed")
    assert stats.messages == 2
    assert stats.closed_bars == 1  # 12:03 arrived live
    # 1st connection (12:00:05, last 5 min): 11:55..11:59 were missing.
    # 2nd connection (12:03:10): 12:00 closed while only an unfinished update had arrived,
    # so 12:00, 12:01 and 12:02 come from the REST API.
    assert stats.repaired_bars == 5 + 3
    stored = load_bars(INST, M1, tmp_path)
    expected = [T0 + timedelta(minutes=m) for m in range(-5, 4)]
    assert stored["open_time"].to_list() == expected
    assert stored.filter(pl.col("source") == "binance_ws")["open_time"].to_list() == [
        T0 + timedelta(minutes=3)
    ]
    assert len(urls) == 2
    assert all(u.endswith("/stream?streams=btcusdt@kline_1m") for u in urls)


def test_run_live_backs_off_after_failed_connection(tmp_path: Path) -> None:
    start = T0 + timedelta(seconds=5)
    clock = SimulatedClock(start)
    attempts: list[str] = []

    def connect(url: str) -> FakeSocket:
        attempts.append(url)
        clock.advance_to(start + timedelta(minutes=2 * len(attempts)))
        raise OSError("network down")

    stats = asyncio.run(
        run_live(
            ["BTCUSDT"],
            interval=M1,
            client=fake_rest([], start),
            clock=clock,
            duration=timedelta(minutes=5),
            lookback=timedelta(minutes=1),
            root=tmp_path,
            connect=connect,
            max_backoff_seconds=0,
        )
    )
    assert stats.connections == 0
    assert len(attempts) == 3  # stops once the duration has passed
    assert stats.errors == ["OSError: network down"] * 3


def test_cli_live_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(cli.app, ["live", "record", "--minutes", "1"]).exit_code == 1
    month = datetime(2026, 12, 1, tzinfo=UTC)
    history = pl.DataFrame(
        {
            "rebalance_time": [month, month],
            "available_time": [month, month],
            "rank": [2, 1],
            "instrument_id": ["BINANCE:ETHUSDT", "BINANCE:BTCUSDT"],
            "adv_usdt": [5e8, 1.2e9],
            "history_days": [1644, 1644],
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
    seen: dict[str, Any] = {}

    async def fake_run_live(symbols: list[str], **kwargs: Any) -> LiveStats:
        seen["symbols"] = symbols
        seen.update(kwargs)
        return LiveStats(
            connections=2,
            messages=120,
            closed_bars=4,
            repaired_bars=7,
            errors=["ConnectionClosed: test"],
        )

    monkeypatch.setattr(cli, "run_live", fake_run_live)
    result = runner.invoke(cli.app, ["live", "record", "--interval", "1m", "--minutes", "5"])
    assert result.exit_code == 0, result.output
    assert seen["symbols"] == ["BTCUSDT", "ETHUSDT"]
    assert seen["duration"] == timedelta(minutes=5)
    assert seen["interval"] == M1
    assert "Gravando candles de 1m de 2 moedas por 5 min" in result.output
    assert "Candles fechados gravados ao vivo: 4" in result.output
    assert "Candles que faltavam e foram buscados na API: 7" in result.output
    assert "Quedas de conexão: 1" in result.output
