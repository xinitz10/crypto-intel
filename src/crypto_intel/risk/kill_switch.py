"""Kill switch (F4.02, SPEC §11): the emergency stop, in levels, saved to disk.

Levels are cumulative (each one does everything the previous does):

* ``NORMAL`` (0): trading as usual;
* ``BLOCK_NEW`` (1): no order that adds risk; reducing a position is still allowed;
* ``CANCEL_OPEN`` (2): also cancel every open order;
* ``FLATTEN_SHORT`` (3): also sell every position of the short-term sleeve.

Rules:

* ``trigger`` only raises the level (a lower request is logged and ignored): an alarm
  can never relax another alarm;
* only ``reset`` lowers it, always back to ``NORMAL``, with a person's name and a reason.
  Reset is manual on purpose (CLI only, never from Telegram nor automatic);
* every change is appended to an audit log (JSON lines) and the state is written
  atomically (temporary file + rename), so a crash never leaves half a file;
* fail closed: an unreadable state file, or a missing state file when the log exists,
  loads as ``BLOCK_NEW`` with the reason "estado ilegível".
"""

from __future__ import annotations

import json
import os
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import IntEnum
from pathlib import Path
from typing import Any

from crypto_intel.core.clock import Clock, ensure_utc

STATE_FILE = "kill_switch.json"
LOG_FILE = "kill_switch_log.jsonl"


class KillLevel(IntEnum):
    NORMAL = 0
    BLOCK_NEW = 1
    CANCEL_OPEN = 2
    FLATTEN_SHORT = 3

    @property
    def label(self) -> str:
        return LEVEL_LABELS[self]

    @property
    def blocks_new_risk(self) -> bool:
        return self >= KillLevel.BLOCK_NEW

    @property
    def cancels_open_orders(self) -> bool:
        return self >= KillLevel.CANCEL_OPEN

    @property
    def flattens_short(self) -> bool:
        return self >= KillLevel.FLATTEN_SHORT


LEVEL_LABELS: dict[KillLevel, str] = {
    KillLevel.NORMAL: "normal (operando)",
    KillLevel.BLOCK_NEW: "bloquear ordens novas",
    KillLevel.CANCEL_OPEN: "bloquear e cancelar ordens abertas",
    KillLevel.FLATTEN_SHORT: "bloquear, cancelar e zerar o curto prazo",
}

# CLI / Telegram names (pt-BR, no accents to be easy to type)
LEVEL_NAMES: dict[str, KillLevel] = {
    "bloquear": KillLevel.BLOCK_NEW,
    "cancelar": KillLevel.CANCEL_OPEN,
    "zerar": KillLevel.FLATTEN_SHORT,
}


class KillSwitchError(RuntimeError):
    pass


@dataclass(frozen=True)
class KillState:
    level: KillLevel
    since: datetime | None
    reason: str
    source: str  # "cli", "telegram", "auto:<rule>", "drill", "boot"

    def to_json(self) -> dict[str, Any]:
        return {
            "level": int(self.level),
            "level_name": self.level.name,
            "since": self.since.isoformat() if self.since else None,
            "reason": self.reason,
            "source": self.source,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> KillState:
        since = raw.get("since")
        return cls(
            level=KillLevel(int(raw["level"])),
            since=ensure_utc(datetime.fromisoformat(since)) if since else None,
            reason=str(raw["reason"]),
            source=str(raw["source"]),
        )


NORMAL_STATE = KillState(KillLevel.NORMAL, None, "", "boot")


@dataclass
class KillSwitch:
    """The switch, persisted in ``directory``. Same code in backtest, paper, live and drills."""

    directory: Path
    clock: Clock
    state: KillState = field(init=False, default_factory=lambda: NORMAL_STATE)

    def __post_init__(self) -> None:
        self.state = self._load()

    @property
    def level(self) -> KillLevel:
        return self.state.level

    @property
    def state_path(self) -> Path:
        return self.directory / STATE_FILE

    @property
    def log_path(self) -> Path:
        return self.directory / LOG_FILE

    def trigger(self, level: KillLevel, reason: str, source: str) -> KillState:
        """Raise the level (never lowers it). Returns the state after the call."""
        if level is KillLevel.NORMAL:
            raise KillSwitchError("use reset para voltar ao normal")
        if not reason.strip():
            raise KillSwitchError("diga o motivo do acionamento")
        if level <= self.state.level:
            self._log("trigger_ignored", level, reason, source)
            return self.state
        self._log("trigger", level, reason, source)
        self.state = KillState(level, self.clock.now(), reason.strip(), source)
        self._save()
        return self.state

    def reset(self, reason: str, operator: str) -> KillState:
        """Manual return to NORMAL. Needs who and why."""
        if not reason.strip() or not operator.strip():
            raise KillSwitchError("o reset precisa de quem faz e do motivo")
        self._log("reset", KillLevel.NORMAL, reason, f"manual:{operator.strip()}")
        self.state = KillState(KillLevel.NORMAL, self.clock.now(), reason.strip(), "reset")
        self._save()
        return self.state

    def history(self) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        lines = self.log_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    # -- persistence -------------------------------------------------------------------

    def _load(self) -> KillState:
        if not self.state_path.exists():
            if self.log_path.exists():
                return self._unreadable("arquivo de estado sumiu, mas há histórico")
            return NORMAL_STATE
        try:
            raw: Any = json.loads(self.state_path.read_text(encoding="utf-8"))
            return KillState.from_json(raw)
        except (ValueError, KeyError, TypeError) as exc:
            return self._unreadable(f"arquivo de estado ilegível ({type(exc).__name__})")

    def _unreadable(self, why: str) -> KillState:
        """Fail closed: do not trust a broken state; block new risk until a person checks."""
        state = KillState(KillLevel.BLOCK_NEW, self.clock.now(), f"estado ilegível: {why}", "boot")
        self._log("fail_closed", state.level, state.reason, "boot")
        self.state = state
        self._save()
        return state

    def _save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state.to_json(), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _log(self, action: str, level: KillLevel, reason: str, source: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        record = {
            "time": self.clock.now().isoformat(),
            "action": action,
            "level": int(level),
            "level_name": level.name,
            "previous_level": int(self.state.level),
            "reason": reason.strip(),
            "source": source,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())


@dataclass(frozen=True)
class OpenOrderRef:
    client_order_id: str
    sleeve: str
    instrument: str


@dataclass(frozen=True)
class PositionRef:
    sleeve: str
    instrument: str
    qty: Decimal


@dataclass(frozen=True)
class KillPlan:
    """What the execution side must do for a level. Pure: computing it sends nothing."""

    level: KillLevel
    block_new: bool
    cancel: tuple[str, ...]
    flatten: tuple[PositionRef, ...]


def plan_actions(
    level: KillLevel, open_orders: list[OpenOrderRef], positions: list[PositionRef]
) -> KillPlan:
    cancel = tuple(o.client_order_id for o in open_orders) if level.cancels_open_orders else ()
    flatten = (
        tuple(p for p in positions if p.sleeve == "short" and p.qty > 0)
        if level.flattens_short
        else ()
    )
    return KillPlan(level, level.blocks_new_risk, cancel, flatten)


def level_for_breach(failed_checks: set[str]) -> KillLevel:
    """Automatic escalation for limit breaches (SPEC §11). The total drawdown stops
    everything and needs a human reset; daily loss and other vetoes only block the trade
    (the engine already vetoes it), so they do not trip the switch."""
    if "drawdown" in failed_checks:
        return KillLevel.CANCEL_OPEN
    return KillLevel.NORMAL


def level_timeline(history: list[dict[str, Any]]) -> Callable[[datetime], KillLevel]:
    """The switch level at any moment, rebuilt from its audit log (paper replay, F4.11).

    ``trigger`` and ``fail_closed`` raise the level, ``reset`` brings it back to NORMAL;
    ``trigger_ignored`` changes nothing. Before the first record the level is NORMAL."""
    changes: list[tuple[datetime, KillLevel]] = []
    for record in history:
        action = record.get("action")
        if action not in {"trigger", "fail_closed", "reset"}:
            continue
        at = ensure_utc(datetime.fromisoformat(str(record["time"])))
        level = KillLevel.NORMAL if action == "reset" else KillLevel(int(record["level"]))
        changes.append((at, level))
    changes.sort(key=lambda c: c[0])
    times = [c[0] for c in changes]

    def level_at(t: datetime) -> KillLevel:
        i = bisect_right(times, t)
        return changes[i - 1][1] if i else KillLevel.NORMAL

    return level_at
