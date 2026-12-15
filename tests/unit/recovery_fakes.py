"""Fakes for the crash-and-restart tests (F4.04)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx

from tests.integration.test_testnet_demo import MS, FakeTestnet


class QueryableTestnet(FakeTestnet):
    """FakeTestnet that also answers GET /api/v3/order and /api/v3/myTrades."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path in ("/api/v3/order", "/api/v3/myTrades"):
            p = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
            if path == "/api/v3/myTrades":
                order = self.orders[int(p["orderId"]) - 1]
                return httpx.Response(200, json=[self._trade(int(p["orderId"]), order)])
            for n, order in enumerate(self.orders, 1):
                if order["newClientOrderId"] == p["origClientOrderId"]:
                    return httpx.Response(200, json=self._order(n, order))
            return httpx.Response(400, json={"code": -2013, "msg": "Order does not exist."})
        return super().__call__(request)

    @staticmethod
    def _order(n: int, p: dict[str, str]) -> dict[str, Any]:
        return {
            "symbol": "BTCUSDT",
            "orderId": n,
            "clientOrderId": p["newClientOrderId"],
            "updateTime": MS,
            "executedQty": p["quantity"],
            "status": "FILLED",
        }

    @staticmethod
    def _trade(n: int, p: dict[str, str]) -> dict[str, Any]:
        return {
            "id": n,
            "price": "100010.00" if p["side"] == "BUY" else "99990.00",
            "qty": p["quantity"],
            "commission": "0.00000020" if p["side"] == "BUY" else "0.02",
            "commissionAsset": "BTC" if p["side"] == "BUY" else "USDT",
            "isMaker": False,
            "time": MS,
        }


class CrashAfterSend:
    """Wraps ``new_order``: the exchange gets the order, then the process 'dies'."""

    class Crash(BaseException):  # not an Exception: nothing may swallow it
        pass

    def __init__(self, send: Callable[[dict[str, str]], dict[str, Any]]) -> None:
        self._send = send

    def __call__(self, params: dict[str, str]) -> dict[str, Any]:
        self._send(params)
        raise CrashAfterSend.Crash
