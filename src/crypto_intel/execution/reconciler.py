"""Reconciliation (F4.07, SPEC §12): compare what the robot believes with the exchange.

Run at boot (after ``recover_open_orders``) and periodically. Any difference goes to the
reconciliation kill-switch trigger (``AutoKillMonitor.check_reconciliation``), which stops
new orders and cancels open ones until a person checks.

What is compared:

* **open orders**: each order open in our book must be open at the exchange, with the
  same executed quantity; each open order at the exchange that carries one of our ids
  (``l-``/``m-``/``s-`` prefix, see ``make_client_order_id``) must be open in our book;
  orders with other ids are the owner's personal orders and are ignored;
* **balances**: the exchange must hold at least what the robot's ledger says it holds,
  for every asset (free + locked). More is fine: the account also has personal funds.
  A small ``tolerance`` per asset absorbs rounding dust.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from crypto_intel.execution.oms import OrderManager

ROBOT_ID = re.compile(r"^[lms]-[A-Za-z0-9]+-[0-9a-f]+$")
ZERO = Decimal(0)


@dataclass(frozen=True)
class ExchangeOrder:
    client_order_id: str
    instrument: str
    executed_qty: Decimal


@dataclass(frozen=True)
class ExchangeSnapshot:
    """What the exchange reports, already parsed: totals per asset and open orders."""

    balances: Mapping[str, Decimal]
    open_orders: tuple[ExchangeOrder, ...]
    instruments: frozenset[str] = field(default_factory=frozenset[str])
    """Instruments whose open orders were fetched; others are not judged."""


def is_robot_order(client_order_id: str) -> bool:
    return bool(ROBOT_ID.match(client_order_id))


def reconcile(
    oms: OrderManager,
    expected_holdings: Mapping[str, Decimal],
    snapshot: ExchangeSnapshot,
    tolerance: Mapping[str, Decimal] | None = None,
) -> list[str]:
    """Differences in plain pt-BR; an empty list means everything matches."""
    diffs: list[str] = []
    at_exchange = {o.client_order_id: o for o in snapshot.open_orders}
    for order in oms.open_orders():
        coid = order.intent.client_order_id
        if order.intent.instrument not in snapshot.instruments:
            diffs.append(f"{coid}: ordens de {order.intent.instrument} não foram consultadas")
            continue
        theirs = at_exchange.get(coid)
        if theirs is None:
            diffs.append(f"{coid}: aberta aqui ({order.status.value}), fechada ou ausente lá")
        elif theirs.executed_qty != order.reported_qty:
            diffs.append(
                f"{coid}: executado {order.reported_qty} aqui, {theirs.executed_qty} na corretora"
            )
    ours = {o.intent.client_order_id for o in oms.open_orders()}
    for coid, theirs in at_exchange.items():
        if is_robot_order(coid) and coid not in ours:
            known = coid in oms.orders
            what = "fechada aqui" if known else "desconhecida aqui"
            diffs.append(f"{coid}: aberta na corretora ({theirs.instrument}), {what}")
    tol = tolerance or {}
    for asset, expected in sorted(expected_holdings.items()):
        if expected <= ZERO:
            continue
        held = snapshot.balances.get(asset, ZERO)
        if held + tol.get(asset, ZERO) < expected:
            diffs.append(f"saldo de {asset}: o robô espera {expected}, a corretora tem {held}")
    return diffs
