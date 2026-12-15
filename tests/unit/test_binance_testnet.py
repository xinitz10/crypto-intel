from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from crypto_intel.core.clock import SimulatedClock
from crypto_intel.execution.adapters.binance_testnet import (
    BinanceTestnetClient,
    BinanceTestnetCredentials,
    BinanceTestnetNotConfiguredError,
    load_credentials,
    sign,
)

NOW = datetime(2026, 12, 14, 23, 0, tzinfo=UTC)
CREDS = BinanceTestnetCredentials("abcd1234efgh5678", "s3cr3t-value")


def test_signature_is_hmac_sha256_hex() -> None:
    # openssl: echo -n "a=1&timestamp=2" | openssl dgst -sha256 -hmac key
    assert sign("a=1&timestamp=2", "key") == (
        "f73d4ab116138b1fccce2abfc2db93d266b5b01d1fb0b7f95be0ed7c25086079"
    )


def test_secret_never_in_repr() -> None:
    assert "s3cr3t" not in repr(CREDS) and "abcd...5678" in repr(CREDS)


def test_load_credentials_from_dotenv_and_missing(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("BINANCE_TESTNET_API_KEY=k123456789\nBINANCE_TESTNET_API_SECRET='s'\n")
    creds = load_credentials(env={}, dotenv=dotenv)
    assert creds.api_key == "k123456789"
    assert creds.secret == "s"  # noqa: S105 (fake test value)
    with pytest.raises(BinanceTestnetNotConfiguredError, match="BINANCE_TESTNET_API_SECRET"):
        load_credentials(env={"BINANCE_TESTNET_API_KEY": "k"}, dotenv=tmp_path / "none")


def test_refuses_any_host_but_testnet() -> None:
    with pytest.raises(ValueError, match="testnet"):
        BinanceTestnetClient(CREDS, SimulatedClock(NOW), base_url="https://api.binance.com")


def test_account_request_is_signed() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        seen["path"] = request.url.path
        seen["key"] = request.headers["X-MBX-APIKEY"]
        seen["query"] = request.url.query.decode()
        return httpx.Response(200, json={"canTrade": True, "accountType": "SPOT", "balances": []})

    client = BinanceTestnetClient(
        CREDS, SimulatedClock(NOW), client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert client.account()["accountType"] == "SPOT"
    assert seen["host"] == "testnet.binance.vision" and seen["path"] == "/api/v3/account"
    assert seen["key"] == CREDS.api_key
    unsigned, signature = seen["query"].rsplit("&signature=", 1)
    assert signature == sign(unsigned, CREDS.secret)
    params = parse_qs(unsigned)
    assert params["timestamp"] == [str(int(NOW.timestamp() * 1000))]
    assert params["omitZeroBalances"] == ["true"] and params["recvWindow"] == ["5000"]
    assert CREDS.secret not in seen["query"]


def test_error_shows_binance_code() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, content=json.dumps({"code": -2015, "msg": "Invalid API-key"}))

    client = BinanceTestnetClient(
        CREDS, SimulatedClock(NOW), client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(httpx.HTTPStatusError, match="-2015: Invalid API-key"):
        client.account()


def test_cli_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BINANCE_TESTNET_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_TESTNET_API_SECRET", raising=False)
    run = CliRunner()
    missing = run.invoke(cli.app, ["testnet", "check"])
    assert missing.exit_code == 1 and "não configurada" in missing.output

    (tmp_path / ".env").write_text(
        f"BINANCE_TESTNET_API_KEY={CREDS.api_key}\nBINANCE_TESTNET_API_SECRET={CREDS.secret}\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        balances = [
            {"asset": "USDT", "free": "10000.00000000", "locked": "0"},
            {"asset": "BTC", "free": "1.00000000", "locked": "0"},
            {"asset": "XYZ", "free": "5", "locked": "0"},
        ]
        return httpx.Response(
            200, json={"canTrade": True, "accountType": "SPOT", "balances": balances}
        )

    real_init = BinanceTestnetClient.__init__

    def fake_init(
        self: BinanceTestnetClient, credentials: BinanceTestnetCredentials, clock: SimulatedClock
    ) -> None:
        real_init(
            self, credentials, clock, client=httpx.Client(transport=httpx.MockTransport(handler))
        )

    monkeypatch.setattr(BinanceTestnetClient, "__init__", fake_init)
    out = run.invoke(cli.app, ["testnet", "check"])
    assert out.exit_code == 0, out.output
    assert "abcd...5678" in out.output and CREDS.secret not in out.output
    assert "USDT: 10.000,00 livre" in out.output and "BTC: 1,00000000 livre" in out.output
    assert "Moedas com saldo: 3" in out.output


def test_server_time() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v3/time"
        assert "X-MBX-APIKEY" not in request.headers  # public endpoint
        return httpx.Response(200, json={"serverTime": 1797289200123})

    client = BinanceTestnetClient(
        CREDS, SimulatedClock(NOW), client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert client.server_time() == datetime(2026, 12, 14, 23, 0, 0, 123000, tzinfo=UTC)


@pytest.mark.parametrize(("offset_s", "code", "text"), [(0, 0, "ok"), (-5, 2, "FORA")])
def test_cli_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offset_s: int, code: int, text: str
) -> None:
    import shutil  # noqa: PLC0415
    from datetime import timedelta  # noqa: PLC0415

    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.core.clock import SystemClock  # noqa: PLC0415
    from crypto_intel.interfaces import cli  # noqa: PLC0415

    (tmp_path / "configs").mkdir()
    shutil.copy(Path("configs/base.yaml").resolve(), tmp_path / "configs/base.yaml")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", CREDS.api_key)
    monkeypatch.setenv("BINANCE_TESTNET_API_SECRET", CREDS.secret)

    def handler(request: httpx.Request) -> httpx.Response:
        exchange = SystemClock().now() + timedelta(seconds=offset_s)
        return httpx.Response(200, json={"serverTime": int(exchange.timestamp() * 1000)})

    real_init = BinanceTestnetClient.__init__

    def fake_init(
        self: BinanceTestnetClient, credentials: BinanceTestnetCredentials, clock: SystemClock
    ) -> None:
        real_init(
            self, credentials, clock, client=httpx.Client(transport=httpx.MockTransport(handler))
        )

    monkeypatch.setattr(BinanceTestnetClient, "__init__", fake_init)
    out = CliRunner().invoke(cli.app, ["testnet", "relogio"])
    assert out.exit_code == code, out.output
    assert text in out.output and "1.000 ms" in out.output
