"""Kill switch by Telegram, with a PIN (F4.02). Transport-free: the real bot comes in F4.08.

``KillCommandHandler.handle(chat_id, text)`` receives a message and returns the reply
(``None`` = stay silent). It needs no network, so it is tested now; the bot of F4.08
only has to pass messages in and replies out.

Commands (only from the one allowed chat id; any other chat gets no answer at all):

* ``/status``: current level;
* ``/parar <bloquear|cancelar|zerar> <PIN> [motivo]``: raise the level;
* ``/reset``: refused on purpose. Going back to normal is done only at the computer.

Safety:

* the PIN is never stored, only a salted scrypt hash (``CI_KILL_PIN_HASH``), compared in
  constant time;
* after ``MAX_ATTEMPTS`` wrong PINs the command is locked for ``LOCKOUT``;
* the reply asks to delete the message with the PIN from the chat history.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from crypto_intel.core.clock import Clock
from crypto_intel.risk.kill_switch import LEVEL_NAMES, KillSwitch

PIN_ENV = "CI_KILL_PIN_HASH"
CHAT_ENV = "CI_TELEGRAM_CHAT_ID"
MAX_ATTEMPTS = 3
LOCKOUT = timedelta(minutes=15)
MIN_PIN_LEN = 6
_N, _R, _P = 2**14, 8, 1


def hash_pin(pin: str, salt: bytes | None = None) -> str:
    if len(pin) < MIN_PIN_LEN or not pin.isdigit():
        raise ValueError(f"o PIN precisa de pelo menos {MIN_PIN_LEN} dígitos (só números)")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(pin.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    enc = base64.b64encode
    return f"scrypt${enc(salt).decode()}${enc(digest).decode()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except ValueError:
        return False
    digest = hashlib.scrypt(pin.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return hmac.compare_digest(digest, expected)


class AlertSender(Protocol):
    """Where alerts go. The Telegram bot (F4.08) will implement it; tests use a list."""

    def send(self, text: str, severity: str) -> None: ...


@dataclass
class RecordingAlerts:
    """Stub sender: keeps the alerts in memory (tests, drills, before the bot exists)."""

    sent: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def send(self, text: str, severity: str) -> None:
        self.sent.append((severity, text))


@dataclass
class KillCommandHandler:
    switch: KillSwitch
    allowed_chat_id: int
    pin_hash: str
    clock: Clock
    alerts: AlertSender
    failures: int = 0
    locked_until: datetime | None = None

    def handle(self, chat_id: int, text: str) -> str | None:
        if chat_id != self.allowed_chat_id:
            return None  # unknown chat: do not even confirm the bot exists
        parts = text.strip().split()
        if not parts:
            return None
        command = parts[0].lower().split("@", 1)[0]
        if command == "/status":
            st = self.switch.state
            since = f" desde {st.since:%d/%m %H:%M} UTC" if st.since else ""
            return f"Botão de emergência: {st.level.label}{since}. {st.reason}".strip()
        if command == "/reset":
            return "O reset só pode ser feito no computador: ci kill reset."
        if command == "/parar":
            return self._stop(parts[1:])
        return "Comandos: /status, /parar <bloquear|cancelar|zerar> <PIN> [motivo]"

    def _stop(self, args: list[str]) -> str:
        now = self.clock.now()
        if self.locked_until is not None and now < self.locked_until:
            return f"Bloqueado por PIN errado até {self.locked_until:%H:%M} UTC."
        if len(args) < 2 or args[0].lower() not in LEVEL_NAMES:
            return "Use: /parar <bloquear|cancelar|zerar> <PIN> [motivo]"
        level = LEVEL_NAMES[args[0].lower()]
        if not verify_pin(args[1], self.pin_hash):
            self.failures += 1
            if self.failures >= MAX_ATTEMPTS:
                self.locked_until = now + LOCKOUT
                self.failures = 0
                self.alerts.send("PIN errado 3 vezes no Telegram: comando bloqueado", "critico")
                return f"PIN errado. Comando bloqueado por {LOCKOUT.seconds // 60} minutos."
            return "PIN errado."
        self.failures = 0
        reason = " ".join(args[2:]) or "acionado pelo Telegram"
        before = self.switch.level
        state = self.switch.trigger(level, reason, "telegram")
        self.alerts.send(f"Botão de emergência: {state.level.label} ({reason})", "critico")
        note = " Apague esta mensagem com o PIN do histórico do chat."
        if state.level == before:
            return f"Já estava em '{before.label}' (nada mudou).{note}"
        return f"Feito: {state.level.label}.{note}"
