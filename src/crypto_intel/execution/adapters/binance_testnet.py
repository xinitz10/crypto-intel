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

    def _signed_get(self, path: str, params: dict[str, str]) -> Any:
        stamp = int(self._clock.now().timestamp() * 1000)
        query = urlencode({**params, "recvWindow": RECV_WINDOW_MS, "timestamp": stamp})
        query += f"&signature={sign(query, self._credentials.secret)}"
        response = self._client.get(
            f"{self._base_url}{path}?{query}",
            headers={"X-MBX-APIKEY": self._credentials.api_key},
        )
        if response.status_code >= httpx.codes.BAD_REQUEST:
            try:
                body = response.json()
                detail = f"{body.get('code')}: {body.get('msg')}"
            except ValueError:
                detail = response.text[:200]
            raise httpx.HTTPStatusError(
                f"testnet HTTP {response.status_code} ({detail})",
                request=response.request,
                response=response,
            )
        return response.json()

    def account(self) -> dict[str, Any]:
        """Account info with only the non-zero balances (weight 20)."""
        body: dict[str, Any] = self._signed_get("/api/v3/account", {"omitZeroBalances": "true"})
        return body
