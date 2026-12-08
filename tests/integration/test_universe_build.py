"""End-to-end universe build against a small fake data.binance.vision (no network)."""

import hashlib
import io
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl
import pytest
from typer.testing import CliRunner

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.core.market import BarInterval
from crypto_intel.data.connectors.binance_vision import BinanceVisionClient
from crypto_intel.data.connectors.binance_vision_listing import BinanceVisionLister
from crypto_intel.data.ingest.universe import (
    UniverseBuildError,
    UniverseBuildReport,
    build_universe,
    ingest_universe_bars,
    load_exclusions,
    load_universe_history,
    rebalance_times,
    universe_symbols,
)
from crypto_intel.data.universe import Rename, UniverseConfig
from crypto_intel.interfaces import cli

LIST_URL = "https://list.test/bucket"
S3 = "http://s3.amazonaws.com/doc/2006-03-01/"
# symbol -> (first day, last day, daily quote volume)
MARKET = {
    "BTCUSDT": (date(2024, 1, 1), date(2024, 7, 7), 9_000.0),
    "DEADUSDT": (date(2024, 1, 1), date(2024, 3, 31), 8_000.0),  # delisted in March
    "ALPHAUSDT": (date(2024, 1, 1), date(2024, 7, 7), 5_000.0),
    "USDCUSDT": (date(2024, 1, 1), date(2024, 7, 7), 1e9),  # stablecoin
    "BTCUPUSDT": (date(2024, 1, 1), date(2024, 3, 31), 1e9),  # leveraged token
}
LAST_MONTHLY = date(2024, 5, 1)  # June 2024 monthly archives "not yet published"
CLOCK = SimulatedClock(datetime(2024, 7, 8, tzinfo=UTC))


def cfg() -> UniverseConfig:
    return UniverseConfig.model_validate(
        {
            "exchange": "binance",
            "market": "spot",
            "quote_asset": "USDT",
            "max_assets": 2,
            "min_adv_usdt": 1_000.0,
            "adv_window_days": 30,
            "min_bars_in_window": 25,
            "min_history_days": 60,
            "continuity_break_days": 7,
            "max_staleness_days": 2,
            "rebalance": "monthly",
            "history_start": "2024-01",
            "exclude_stablecoins": ["USDC"],
            "exclude_fiat": [],
            "exclude_derivative_tokens": [],
            "leveraged_token_suffixes": ["UP", "DOWN"],
        }
    )


def _zip(name: str, days: list[date], volume: float) -> bytes:
    rows: list[str] = []
    for d in days:
        open_ms = int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp() * 1000)
        close_ms = open_ms + 86_400_000 - 1
        rows.append(f"{open_ms},1,1,1,1,1,{close_ms},{volume},10,0.5,{volume / 2},0")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(name.replace(".zip", ".csv"), "\n".join(rows) + "\n")
    return buffer.getvalue()


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def build_files() -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for symbol, (first, last, volume) in MARKET.items():
        for d in _days(first, last):
            month = d.replace(day=1)
            if month <= LAST_MONTHLY:
                name = f"{symbol}-1d-{month:%Y-%m}.zip"
                key = f"data/spot/monthly/klines/{symbol}/1d/{name}"
                if key not in files:
                    next_month = (month + timedelta(days=32)).replace(day=1)
                    month_end = min(last, next_month - timedelta(days=1))
                    files[key] = _zip(name, _days(month, month_end), volume)
            else:
                name = f"{symbol}-1d-{d:%Y-%m-%d}.zip"
                files[f"data/spot/daily/klines/{symbol}/1d/{name}"] = _zip(name, [d], volume)
    for key in list(files):
        digest = hashlib.sha256(files[key]).hexdigest()
        files[key + ".CHECKSUM"] = f"{digest}  {key.rsplit('/', 1)[-1]}\n".encode()
    return files


def _listing(prefix: str, keys: list[str]) -> str:
    children = sorted({k[len(prefix) :].split("/", 1)[0] for k in keys if k.startswith(prefix)})
    prefixes = "".join(
        f"<CommonPrefixes><Prefix>{prefix}{c}/</Prefix></CommonPrefixes>"
        for c in children
        if any(k.startswith(f"{prefix}{c}/") for k in keys)
    )
    contents = "".join(
        f"<Contents><Key>{k}</Key></Contents>"
        for k in keys
        if k.startswith(prefix) and "/" not in k[len(prefix) :]
    )
    return (
        f'<ListBucketResult xmlns="{S3}"><IsTruncated>false</IsTruncated>'
        f"{prefixes}{contents}</ListBucketResult>"
    )


def fake_exchange() -> tuple[httpx.MockTransport, list[str]]:
    files = build_files()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "list.test":
            prefix = request.url.params["prefix"]
            return httpx.Response(200, text=_listing(prefix, list(files)))
        key = request.url.path.lstrip("/")
        requested.append(key)
        return httpx.Response(200, content=files[key]) if key in files else httpx.Response(404)

    return httpx.MockTransport(handler), requested


def test_rebalance_times_never_in_the_future() -> None:
    times = rebalance_times(date(2024, 5, 1), date(2024, 12, 1), CLOCK)
    assert [t.month for t in times] == [5, 6, 7]


def test_build_universe_end_to_end(tmp_path: Path) -> None:
    transport, requested = fake_exchange()
    http = httpx.Client(transport=transport)
    report = build_universe(
        BinanceVisionLister(client=http, list_url=LIST_URL),
        BinanceVisionClient(client=http, base_url="https://files.test", backoff_seconds=0),
        CLOCK,
        cfg(),
        start=date(2024, 4, 1),
        end=date(2024, 12, 1),
        root=tmp_path,
    )
    assert report.symbols_listed == 5
    assert {e.symbol for e in report.exclusions} == {"USDCUSDT", "BTCUPUSDT"}
    assert report.candidates == 3
    assert report.active_symbols == 2  # DEAD stopped publishing archives in March

    # the delisted symbol never triggers day-by-day requests for months after its delisting
    assert not any("DEADUSDT" in k and "/daily/" in k for k in requested)

    history = load_universe_history(tmp_path)
    by_month = {
        t.month: ids for t, ids in history.group_by("rebalance_time").agg("instrument_id").rows()
    }
    assert by_month[4] == ["BINANCE:BTCUSDT", "BINANCE:DEADUSDT"]  # DEAD still trading
    assert by_month[5] == ["BINANCE:BTCUSDT", "BINANCE:ALPHAUSDT"]  # DEAD delisted: out
    # July needs June bars, which only exist as daily archives
    assert by_month[7] == ["BINANCE:BTCUSDT", "BINANCE:ALPHAUSDT"]
    assert set(load_exclusions(tmp_path)["reason"]) == {"stablecoin", "token alavancado"}

    # a second run reuses everything already stored
    again = build_universe(
        BinanceVisionLister(client=http, list_url=LIST_URL),
        BinanceVisionClient(client=http, base_url="https://files.test", backoff_seconds=0),
        CLOCK,
        cfg(),
        start=date(2024, 4, 1),
        end=date(2024, 12, 1),
        root=tmp_path,
    )
    assert again.files_downloaded == 0
    assert again.history.equals(report.history)


def test_cli_universe_show(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    runner = CliRunner()
    empty = runner.invoke(cli.app, ["universe", "show"])
    assert empty.exit_code == 1
    assert "ci universe build" in empty.output

    transport, _ = fake_exchange()
    http = httpx.Client(transport=transport)
    build_universe(
        BinanceVisionLister(client=http, list_url=LIST_URL),
        BinanceVisionClient(client=http, base_url="https://files.test", backoff_seconds=0),
        CLOCK,
        cfg(),
        start=date(2024, 4, 1),
        end=date(2024, 7, 1),
        root=tmp_path,
    )
    latest = runner.invoke(cli.app, ["universe", "show"])
    assert latest.exit_code == 0, latest.output
    assert "Universo de 2024-07" in latest.output
    assert "BTCUSDT" in latest.output
    april = runner.invoke(cli.app, ["universe", "show", "--month", "2024-04"])
    assert "DEADUSDT" in april.output
    excluded = runner.invoke(cli.app, ["universe", "show", "--exclusions"])
    assert "USDCUSDT" in excluded.output
    assert "stablecoin" in excluded.output


def test_failure_in_one_symbol_blocks_saving(tmp_path: Path) -> None:
    transport, _ = fake_exchange()

    def corrupt(request: httpx.Request) -> httpx.Response:
        if "ALPHAUSDT-1d-2024-02.zip" in request.url.path and "CHECKSUM" not in request.url.path:
            return httpx.Response(200, content=b"not the published file")
        return transport.handle_request(request)

    http = httpx.Client(transport=httpx.MockTransport(corrupt))
    with pytest.raises(UniverseBuildError) as caught:
        build_universe(
            BinanceVisionLister(client=http, list_url=LIST_URL),
            BinanceVisionClient(client=http, base_url="https://files.test", backoff_seconds=0),
            CLOCK,
            cfg(),
            start=date(2024, 4, 1),
            end=date(2024, 7, 1),
            root=tmp_path,
        )
    assert set(caught.value.failures) == {"ALPHAUSDT"}
    assert load_universe_history(tmp_path).is_empty()  # fail closed: nothing saved


def test_cli_universe_build_prints_summary_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, _ = fake_exchange()
    http = httpx.Client(transport=transport)
    report = build_universe(
        BinanceVisionLister(client=http, list_url=LIST_URL),
        BinanceVisionClient(client=http, base_url="https://files.test", backoff_seconds=0),
        CLOCK,
        cfg(),
        start=date(2024, 4, 1),
        end=date(2024, 7, 1),
        root=tmp_path,
    )
    runner = CliRunner()

    def fake_build(*_a: object, **_k: object) -> UniverseBuildReport:
        return report

    monkeypatch.setattr(cli, "build_universe", fake_build)
    ok = runner.invoke(cli.app, ["universe", "build", "--end", "2024-07"])
    assert ok.exit_code == 0, ok.output
    assert "Pares USDT que já existiram na Binance: 5" in ok.output
    assert "token alavancado: 1" in ok.output
    assert "Universo de 2024-07" in ok.output

    def boom(*_a: object, **_k: object) -> None:
        raise UniverseBuildError({"ALPHAUSDT": "ChecksumMismatchError: x"})

    monkeypatch.setattr(cli, "build_universe", boom)
    failed = runner.invoke(cli.app, ["universe", "build", "--end", "2024-07"])
    assert failed.exit_code == 1
    assert "NÃO foi salvo" in failed.output
    assert "ALPHAUSDT" in failed.output


def test_universe_symbols_include_old_names() -> None:
    month = datetime(2024, 10, 1, tzinfo=UTC)
    history = pl.DataFrame({"rebalance_time": [month], "instrument_id": ["BINANCE:POLUSDT"]})
    renamed = cfg().model_copy(
        update={"renames": (Rename(old="MATIC", new="POL", ratio=1, evidence="teste"),)}
    )
    assert universe_symbols(history, renamed) == ["MATICUSDT", "POLUSDT"]


def test_ingest_universe_bars_downloads_only_members(tmp_path: Path) -> None:
    transport, requested = fake_exchange()
    http = httpx.Client(transport=transport)
    lister = BinanceVisionLister(client=http, list_url=LIST_URL)
    files = BinanceVisionClient(client=http, base_url="https://files.test", backoff_seconds=0)
    build_universe(
        lister, files, CLOCK, cfg(), start=date(2024, 4, 1), end=date(2024, 7, 1), root=tmp_path
    )
    requested.clear()
    report = ingest_universe_bars(
        lister, files, CLOCK, cfg(), interval=BarInterval.D1, root=tmp_path
    )
    # BTC, DEAD (in April) and ALPHA were members; excluded pairs are never requested
    assert report.symbols == ["ALPHAUSDT", "BTCUSDT", "DEADUSDT"]
    assert report.files_already_present > 0  # stored by the build: no new download
    # only July 1-7 (current month for this clock) is new: 7 daily files x 2 active pairs
    assert report.files_downloaded == 14
    # June and July come from daily archives for the two pairs still trading
    assert report.months_from_daily == 4
    assert not any("USDCUSDT" in k for k in requested)


def test_ingest_universe_bars_without_universe(tmp_path: Path) -> None:
    transport, _ = fake_exchange()
    http = httpx.Client(transport=transport)
    report = ingest_universe_bars(
        BinanceVisionLister(client=http, list_url=LIST_URL),
        BinanceVisionClient(client=http, base_url="https://files.test", backoff_seconds=0),
        CLOCK,
        cfg(),
        interval=BarInterval.D1,
        root=tmp_path,
    )
    assert report.symbols == []
