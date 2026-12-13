"""Carry out a kill switch plan (F4.02): cancel open orders, ask to flatten the short sleeve.

The plan comes from ``risk.kill_switch.plan_actions``. Here:

* every order in ``plan.cancel`` is cancelled at the broker and the OMS records the answer;
  a cancel that fails is reported (the caller keeps the switch on and alerts a person);
* every position in ``plan.flatten`` becomes a ``TargetPosition`` of zero. It goes
  through the risk engine like any other target (reducing is always approved) and then
  through the normal order path: the kill switch never bypasses the OMS.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from crypto_intel.core.events import OrderUpdate, SleeveId, TargetPosition
from crypto_intel.core.ports import Broker
from crypto_intel.execution.oms import OrderManager, OrderStateError
from crypto_intel.risk.kill_switch import KillPlan, OpenOrderRef, PositionRef


@dataclass
class KillExecution:
    cancelled: list[str] = field(default_factory=list[str])
    failed: list[str] = field(default_factory=list[str])
    flatten_targets: list[TargetPosition] = field(default_factory=list[TargetPosition])

    @property
    def ok(self) -> bool:
        return not self.failed


def open_order_refs(oms: OrderManager) -> list[OpenOrderRef]:
    return [
        OpenOrderRef(o.intent.client_order_id, o.intent.sleeve.value, o.intent.instrument)
        for o in oms.open_orders()
    ]


def execute_plan(
    plan: KillPlan, oms: OrderManager, broker: Broker, at: datetime, *, reason: str
) -> KillExecution:
    result = KillExecution()
    for coid in plan.cancel:
        try:
            events = broker.cancel(coid, at)
            updates = [e for e in events if isinstance(e, OrderUpdate)]
            for update in updates:
                oms.apply_update(update)
        except (OrderStateError, RuntimeError, ValueError) as exc:
            result.failed.append(f"{coid}: {exc}")
            continue
        if oms.orders[coid].is_open:
            result.failed.append(f"{coid}: a corretora não confirmou o cancelamento")
        else:
            result.cancelled.append(coid)
    result.flatten_targets = [_flatten(p, at, reason) for p in plan.flatten]
    return result


def _flatten(position: PositionRef, at: datetime, reason: str) -> TargetPosition:
    key = f"kill:{position.sleeve}:{position.instrument}:{at.isoformat()}"
    return TargetPosition(
        event_id=key,
        event_time=at,
        available_time=at,
        correlation_id=key,
        sleeve=SleeveId(position.sleeve),
        strategy_id="KILL",
        instrument=position.instrument,
        target_qty=Decimal(0),
        signal_id=f"kill_switch:{reason[:40]}",
    )
