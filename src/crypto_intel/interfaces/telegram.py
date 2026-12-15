"""Telegram alerts through a bot (Bot API, HTTPS).

Requests go to ``https://api.telegram.org/bot<token>/METHOD``; every answer is JSON with
``ok`` and either ``result`` or ``description``/``error_code`` (core.telegram.org/bots/api,
checked 2026-12-15). ``getUpdates`` returns recent messages sent to the bot; each
``message.chat`` has ``id``, ``type`` ("private" for a person) and ``first_name``.
``sendMessage`` takes ``chat_id`` and ``text`` (up to 4096 characters).

The token is a password: it is never printed or logged. Because it sits in the URL, errors
are re-raised with the URL removed.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx

API_URL = "https://api.telegram.org"
TOKEN_ENV = "TELEGRAM_BOT_TOKEN"  # noqa: S105 (variable name, not a secret)
CHAT_ENV = "TELEGRAM_CHAT_ID"
MAX_TEXT = 4096


class TelegramError(RuntimeError):
    """Telegram refused the request or could not be reached (message has no token)."""


class TelegramNotConfiguredError(RuntimeError):
    """The token (or chat id) is missing from the environment / ``.env``."""


@dataclass(frozen=True)
class Chat:
    chat_id: int
    kind: str
    name: str


def read_env(env: Mapping[str, str] | None = None, dotenv: Path = Path(".env")) -> dict[str, str]:
    values: dict[str, str] = {}
    if dotenv.is_file():
        for raw in dotenv.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("'\"")
    return {**values, **(os.environ if env is None else env)}


class TelegramBot:
    def __init__(self, token: str, client: httpx.Client | None = None) -> None:
        if not token:
            raise TelegramNotConfiguredError(f"faltando no .env: {TOKEN_ENV}")
        self._token = token
        self._client = client or httpx.Client(timeout=20.0)

    def __repr__(self) -> str:
        return "TelegramBot(token=***)"

    def _call(self, method: str, payload: dict[str, Any]) -> Any:
        try:
            response = self._client.post(f"{API_URL}/bot{self._token}/{method}", json=payload)
        except httpx.TransportError as exc:
            raise TelegramError(f"sem conexão com o Telegram ({type(exc).__name__})") from None
        try:
            body: dict[str, Any] = response.json()
        except ValueError:
            raise TelegramError(
                f"resposta inesperada do Telegram (HTTP {response.status_code})"
            ) from None
        if not body.get("ok"):
            raise TelegramError(
                f"Telegram recusou ({body.get('error_code', response.status_code)}:"
                f" {body.get('description', 'sem descrição')})"
            )
        return body.get("result")

    def recent_chats(self) -> list[Chat]:
        """People and groups that recently wrote to the bot (newest last, no repeats)."""
        updates: list[dict[str, Any]] = self._call("getUpdates", {"limit": 100}) or []
        seen: dict[int, Chat] = {}
        for update in updates:
            message = cast(
                dict[str, Any], update.get("message") or update.get("edited_message") or {}
            )
            chat = cast(dict[str, Any] | None, message.get("chat"))
            if not chat:
                continue
            name = str(chat.get("first_name") or chat.get("title") or "")
            chat_id = int(chat["id"])
            seen[chat_id] = Chat(chat_id, str(chat.get("type", "")), name)
        return list(seen.values())

    def send(self, chat_id: int | str, text: str) -> None:
        self._call("sendMessage", {"chat_id": chat_id, "text": text[:MAX_TEXT]})


def bot_from_env(env: Mapping[str, str] | None = None, dotenv: Path = Path(".env")) -> TelegramBot:
    return TelegramBot(read_env(env, dotenv).get(TOKEN_ENV, "").strip())


def save_chat_id(chat_id: int, dotenv: Path = Path(".env")) -> bool:
    """Append ``TELEGRAM_CHAT_ID`` to ``.env`` if it is not there yet (never rewrites)."""
    text = dotenv.read_text(encoding="utf-8") if dotenv.is_file() else ""
    if any(line.strip().startswith(f"{CHAT_ENV}=") for line in text.splitlines()):
        return False
    prefix = "" if not text or text.endswith("\n") else "\n"
    with dotenv.open("a", encoding="utf-8") as fh:
        fh.write(f"{prefix}{CHAT_ENV}={chat_id}\n")
    return True


def send_alert(
    text: str, env: Mapping[str, str] | None = None, dotenv: Path = Path(".env")
) -> None:
    """Send ``text`` to the configured chat; raises if Telegram is not configured."""
    values = read_env(env, dotenv)
    chat = values.get(CHAT_ENV, "").strip()
    if not chat:
        raise TelegramNotConfiguredError(f"faltando no .env: {CHAT_ENV} (rode: ci telegram setup)")
    TelegramBot(values.get(TOKEN_ENV, "").strip()).send(chat, text)
