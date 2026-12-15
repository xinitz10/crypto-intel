"""Binance **spot testnet** client: signed, read-only for now (account balances).

Base URL ``https://testnet.binance.vision/api`` and the ``X-MBX-APIKEY`` header (verified
2026-12-14 at developers.binance.com/docs/binance-spot-api-docs/testnet/rest-api/
general-api-information). SIGNED requests: HMAC-SHA-256 of the query string with the
secret, hex encoded, sent as ``signature``; ``timestamp`` in ms; ``recvWindow`` default
5000, max 60000 (testnet/rest-api/request-security). ``GET /api/v3/account`` with
``omitZeroBalances``, weight 20 (rest-api/account-endpoints).

Safety (fail closed): the base URL must be the testnet host, so a real key can never be
used here by mistake. There is no withdrawal function anywhere in this project; the
testnet has no withdrawals. The secret is never logged, printed or put in ``repr``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from crypto_intel.core.clock import Clock

TESTNET_BASE_URL = "https://testnet.binance.vision"
TESTNET_HOST = "testnet.binance.vision"
KEY_ENV = "BINANCE_TESTNET_API_KEY"
SECRET_ENV = "BINANCE_TESTNET_API_SECRET"  # noqa: S105 (variable name, not a secret)
RECV_WINDOW_MS = 5000


class BinanceApiError(httpx.HTTPStatusError):
    """The exchange answered with an error; ``code`` is Binance's error code, if any."""

    def __init__(
        self, message: str, *, request: httpx.Request, response: httpx.Response, code: int | None
    ) -> None:
        super().__init__(message, request=request, response=response)
        self.code = code


class BinanceTestnetNotConfiguredError(RuntimeError):
    """The testnet key or secret is missing from the environment / ``.env``."""


@dataclass(frozen=True)
class BinanceTestnetCredentials:
    api_key: str
    secret: str = field(repr=False)

    def __repr__(self) -> str:
        return f"BinanceTestnetCredentials(api_key='{self.masked_key}', secret=***)"

    @property
    def masked_key(self) -> str:
        return f"{self.api_key[:4]}...{self.api_key[-4:]}" if len(self.api_key) > 8 else "***"


def _read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip().strip("'\"")
    return out


def load_credentials(
    env: Mapping[str, str] | None = None, dotenv: Path = Path(".env")
) -> BinanceTestnetCredentials:
    """Key and secret from the environment, or else from ``.env`` (never versioned)."""
    values = {**_read_dotenv(dotenv), **(os.environ if env is None else env)}
    key, secret = values.get(KEY_ENV, "").strip(), values.get(SECRET_ENV, "").strip()
    if not key or not secret:
        missing = [n for n, v in ((KEY_ENV, key), (SECRET_ENV, secret)) if not v]
        raise BinanceTestnetNotConfiguredError(f"faltando no .env: {', '.join(missing)}")
    return BinanceTestnetCredentials(key, secret)


def sign(query: str, secret: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


class BinanceTestnetClient:
    def __init__(
        self,
        credentials: BinanceTestnetCredentials,
        clock: Clock,
        client: httpx.Client | None = None,
        base_url: str = TESTNET_BASE_URL,
    ) -> None:
        if httpx.URL(base_url).host != TESTNET_HOST:
            raise ValueError(
                f"só a testnet é permitida aqui ({TESTNET_HOST}), recebido: {base_url}"
            )
        self._credentials = credentials
        self._clock = clock
        self._client = client or httpx.Client(timeout=30.0)
        self._base_url = base_url.rstrip("/")

    def _signed(self, method: str, path: str, params: dict[str, str]) -> Any:
        stamp = int(self._clock.now().timestamp() * 1000)
        query = urlencode({**params, "recvWindow": RECV_WINDOW_MS, "timestamp": stamp})
        query += f"&signature={sign(query, self._credentials.secret)}"
        response = self._client.request(
            method,
            f"{self._base_url}{path}?{query}",
            headers={"X-MBX-APIKEY": self._credentials.api_key},
        )
        if response.status_code >= httpx.codes.BAD_REQUEST:
            code: int | None = None
            try:
                body = response.json()
                code = int(body.get("code")) if body.get("code") is not None else None
                detail = f"{body.get('code')}: {body.get('msg')}"
            except (ValueError, TypeError):
                detail = response.text[:200]
            raise BinanceApiError(
                f"testnet HTTP {response.status_code} ({detail})",
                request=response.request,
                response=response,
                code=code,
            )
        return response.json()

    def _signed_get(self, path: str, params: dict[str, str]) -> Any:
        return self._signed("GET", path, params)

    def new_order(self, params: dict[str, str]) -> dict[str, Any]:
        """POST /api/v3/order (weight 1); MARKET and LIMIT answer with FULL by default."""
        body: dict[str, Any] = self._signed("POST", "/api/v3/order", params)
        return body

    def cancel_order(self, symbol: str, client_order_id: str) -> dict[str, Any]:
        """DELETE /api/v3/order by our id (weight 1)."""
        params = {"symbol": symbol, "origClientOrderId": client_order_id}
        body: dict[str, Any] = self._signed("DELETE", "/api/v3/order", params)
        return body

    def query_order(self, symbol: str, client_order_id: str) -> dict[str, Any]:
        """GET /api/v3/order by our id (weight 4): the order as the exchange sees it."""
        params = {"symbol": symbol, "origClientOrderId": client_order_id}
        body: dict[str, Any] = self._signed("GET", "/api/v3/order", params)
        return body

    def my_trades(self, symbol: str, order_id: int) -> list[dict[str, Any]]:
        """GET /api/v3/myTrades for one order (weight 5): fills with fee and trade id."""
        body: list[dict[str, Any]] = self._signed(
            "GET", "/api/v3/myTrades", {"symbol": symbol, "orderId": str(order_id)}
        )
        return body

    def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        """GET /api/v3/openOrders for one symbol (weight 6): orders still open."""
        body: list[dict[str, Any]] = self._signed_get("/api/v3/openOrders", {"symbol": symbol})
        return body

    def server_time(self) -> datetime:
        """GET /api/v3/time (weight 1, public): the exchange clock, to check our own clock."""
        response = self._client.get(f"{self._base_url}/api/v3/time")
        response.raise_for_status()
        millis = int(response.json()["serverTime"])
        return datetime.fromtimestamp(millis / 1000, tz=UTC)

    def account(self) -> dict[str, Any]:
        """Account info with only the non-zero balances (weight 20)."""
        body: dict[str, Any] = self._signed_get("/api/v3/account", {"omitZeroBalances": "true"})
        return body
