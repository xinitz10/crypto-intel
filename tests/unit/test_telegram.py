from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from crypto_intel.interfaces import telegram
from crypto_intel.interfaces.telegram import TelegramBot, TelegramError, save_chat_id

TOKEN = "123456:FAKE-token-value"  # noqa: S105 (fake test value)


def updates(*chats: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "result": [{"update_id": i, "message": {"chat": c}} for i, c in enumerate(chats)],
    }


def bot_with(handler: Any) -> TelegramBot:
    return TelegramBot(TOKEN, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_recent_chats_and_send() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith(f"/bot{TOKEN}/")
        if request.url.path.endswith("/getUpdates"):
            me = {"id": 42, "type": "private", "first_name": "Fellipe"}
            group = {"id": -7, "type": "group", "title": "Grupo"}
            return httpx.Response(200, json=updates(me, group, me))
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {}})

    bot = bot_with(handler)
    chats = bot.recent_chats()
    assert [(c.chat_id, c.kind, c.name) for c in chats] == [
        (42, "private", "Fellipe"),
        (-7, "group", "Grupo"),
    ]
    bot.send(42, "x" * 5000)
    assert sent[0]["chat_id"] == 42 and len(sent[0]["text"]) == telegram.MAX_TEXT
    assert TOKEN not in repr(bot)


def test_errors_never_contain_token() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}
        )

    with pytest.raises(TelegramError, match="401: Unauthorized") as info:
        bot_with(refused).send(1, "oi")
    assert TOKEN not in str(info.value)

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(TelegramError, match="sem conexão") as info2:
        bot_with(offline).send(1, "oi")
    assert TOKEN not in str(info2.value) and info2.value.__cause__ is None


def test_save_chat_id_appends_once(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("POSTGRES_USER=x")  # no final newline
    assert save_chat_id(42, dotenv)
    assert not save_chat_id(99, dotenv)
    assert dotenv.read_text() == "POSTGRES_USER=x\nTELEGRAM_CHAT_ID=42\n"


def test_cli_setup_and_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    monkeypatch.chdir(tmp_path)
    for name in (telegram.TOKEN_ENV, telegram.CHAT_ENV):
        monkeypatch.delenv(name, raising=False)
    run = CliRunner()
    assert "não configurado" in run.invoke(cli.app, ["telegram", "setup"]).output
    (tmp_path / ".env").write_text(f"{telegram.TOKEN_ENV}={TOKEN}\n")
    state: dict[str, Any] = {"chats": [], "sent": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getUpdates"):
            return httpx.Response(200, json=updates(*state["chats"]))
        state["sent"].append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {}})

    real_init = TelegramBot.__init__

    def fake_init(self: TelegramBot, token: str, client: httpx.Client | None = None) -> None:
        real_init(self, token, client=httpx.Client(transport=httpx.MockTransport(handler)))

    monkeypatch.setattr(TelegramBot, "__init__", fake_init)
    empty = run.invoke(cli.app, ["telegram", "setup"])
    assert empty.exit_code == 1 and "mande um" in empty.output
    assert run.invoke(cli.app, ["telegram", "test"]).exit_code == 1  # no chat id yet
    state["chats"] = [
        {"id": 1, "type": "private", "first_name": "A"},
        {"id": 2, "type": "private", "first_name": "B"},
    ]
    many = run.invoke(cli.app, ["telegram", "setup"])
    assert many.exit_code == 1 and "--chat-id" in many.output
    state["chats"] = [{"id": 42, "type": "private", "first_name": "Fellipe"}]
    ok = run.invoke(cli.app, ["telegram", "setup"])
    assert ok.exit_code == 0 and "TELEGRAM_CHAT_ID=42 guardado" in ok.output
    assert "já tem" in run.invoke(cli.app, ["telegram", "setup"]).output
    sent = run.invoke(cli.app, ["telegram", "test"])
    assert sent.exit_code == 0 and state["sent"][0]["chat_id"] == "42"
    for out in (empty.output, many.output, ok.output, sent.output):
        assert TOKEN not in out
