"""Automatic kill-switch triggers (F4.02b, SPEC §11).

The robot reports what it sees; this monitor decides whether to pull the emergency stop:

* ``data_stale``: the newest data of a stream is older than the limit -> ``BLOCK_NEW``;
* ``exchange_errors``: N exchange calls failed in a row -> ``BLOCK_NEW`` (a success resets
  the count);
* ``clock_drift``: the local clock is too far from the exchange's -> ``BLOCK_NEW``;
* ``slippage``: a fill came out worse than the decision price by more than the limit ->
  ``BLOCK_NEW`` (only the adverse side counts: buying higher or selling lower);
* ``reconciliation``: our book disagrees with the exchange -> ``CANCEL_OPEN``;
* ``limits``: a risk-limit breach, mapped by ``level_for_breach``.

Automatic triggers never flatten positions and never lower the level: going back to normal
is always a manual reset (see ``KillSwitch``). A notification (e.g. Telegram) is sent only
when the level actually rises; a failure to notify never stops the trigger itself.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from crypto_intel.core.clock import Clock, ensure_utc
from crypto_intel.core.config import AutoKillConfig
from crypto_intel.risk.kill_switch import KillLevel, KillSwitch, level_for_breach

log = logging.getLogger(__name__)

Notifier = Callable[[str], None]


@dataclass(frozen=True)
class AutoTrigger:
    """One trigger that fired: which rule, which level, and the reason in pt-BR."""

    rule: str
    level: KillLevel
    reason: str


@dataclass
class AutoKillMonitor:
    switch: KillSwitch
    config: AutoKillConfig
    clock: Clock
    notify: Notifier | None = None
    consecutive_errors: int = field(default=0, init=False)

    # -- checks ------------------------------------------------------------------------

    def check_data(self, stream: str, last_available: datetime) -> AutoTrigger | None:
        """``last_available`` is when the newest row of ``stream`` became available."""
        age = (self.clock.now() - ensure_utc(last_available)).total_seconds()
        limit = self.config.dados_atraso_maximo_segundos
        if age <= limit:
            return None
        reason = f"dados atrasados: {stream} sem dado novo há {age:.0f} s (limite {limit} s)"
        return self._fire("data_stale", KillLevel.BLOCK_NEW, reason)

    def record_exchange_call(self, ok: bool, detail: str = "") -> AutoTrigger | None:
        if ok:
            self.consecutive_errors = 0
            return None
        self.consecutive_errors += 1
        limit = self.config.exchange_erros_seguidos
        if self.consecutive_errors < limit:
            return None
        suffix = f" (último: {detail})" if detail else ""
        reason = f"{self.consecutive_errors} erros seguidos da exchange{suffix}"
        return self._fire("exchange_errors", KillLevel.BLOCK_NEW, reason)

    def check_clock(self, exchange_time: datetime) -> AutoTrigger | None:
        drift_ms = abs((self.clock.now() - ensure_utc(exchange_time)).total_seconds()) * 1000
        limit = self.config.relogio_desvio_maximo_ms
        if drift_ms <= limit:
            return None
        reason = f"relógio dessincronizado: {drift_ms:.0f} ms da exchange (limite {limit} ms)"
        return self._fire("clock_drift", KillLevel.BLOCK_NEW, reason)

    def check_fill(
        self, instrument: str, side: str, decision_price: Decimal, fill_price: Decimal
    ) -> AutoTrigger | None:
        """``side`` is ``"buy"`` or ``"sell"``. Only a worse price than decided counts."""
        if decision_price <= 0:
            raise ValueError("decision_price must be positive")
        if side == "buy":
            adverse = (fill_price - decision_price) / decision_price
        elif side == "sell":
            adverse = (decision_price - fill_price) / decision_price
        else:
            raise ValueError(f"side must be 'buy' or 'sell', got {side!r}")
        limit = self.config.slippage_maximo
        if adverse <= limit:
            return None
        reason = (
            f"slippage anormal em {instrument}: {adverse * 100:.2f}% pior que o preço "
            f"da decisão (limite {limit * 100:.2f}%)"
        )
        return self._fire("slippage", KillLevel.BLOCK_NEW, reason)

    def check_reconciliation(self, differences: Iterable[str]) -> AutoTrigger | None:
        diffs = [d for d in differences if d.strip()]
        if not diffs:
            return None
        shown = "; ".join(diffs[:3]) + (f" (+{len(diffs) - 3})" if len(diffs) > 3 else "")
        reason = f"conferência com a exchange não bateu: {shown}"
        return self._fire("reconciliation", KillLevel.CANCEL_OPEN, reason)

    def check_limits(self, failed_checks: set[str]) -> AutoTrigger | None:
        level = level_for_breach(failed_checks)
        if level is KillLevel.NORMAL:
            return None
        reason = "limite de risco violado: " + ", ".join(sorted(failed_checks))
        return self._fire("limits", level, reason)

    # -- internals ---------------------------------------------------------------------

    def _fire(self, rule: str, level: KillLevel, reason: str) -> AutoTrigger:
        before = self.switch.level
        state = self.switch.trigger(level, reason, f"auto:{rule}")
        trigger = AutoTrigger(rule, level, reason)
        if state.level > before:
            log.warning("kill switch automático: %s -> nível %d", rule, int(state.level))
            self._notify(
                f"🚨 Botão de emergência acionado sozinho\n"
                f"Nível {int(state.level)}: {state.level.label}\n"
                f"Motivo: {reason}\n"
                f"Para voltar ao normal: uv run ci kill reset (manual)"
            )
        return trigger

    def _notify(self, text: str) -> None:
        if self.notify is None:
            return
        try:
            self.notify(text)
        except Exception as exc:  # notifying must never undo nor block the stop
            log.error("falha ao avisar o acionamento automático: %s", type(exc).__name__)
