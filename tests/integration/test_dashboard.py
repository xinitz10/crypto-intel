"""Dashboard v1 (F3.06): data helpers, password gate and a headless run of the page."""

import itertools
from datetime import timedelta
from pathlib import Path

import pytest

from crypto_intel.interfaces.dashboard_data import (
    PASSWORD_ENV,
    days_available,
    freshness,
    history_frame,
    load_market,
    m1_changes,
    password_ok,
    regime_spans,
    snapshot_for,
)

from .test_m1 import INSTS, ROOT, setup_data, write
from .test_screening import random_walk

DASHBOARD = ROOT / "src" / "crypto_intel" / "interfaces" / "dashboard.py"


def test_password_check_fails_closed() -> None:
    assert password_ok("abc", "abc")
    assert not password_ok("abd", "abc")
    assert not password_ok("", "abc")
    assert not password_ok("abc", None)  # nothing configured: nobody gets in
    assert not password_ok("", "")


def test_data_helpers_match_the_cli_engines(tmp_path: Path) -> None:
    setup_data(tmp_path)
    data = load_market(INSTS, root=tmp_path)
    days = days_available(data)
    hist = history_frame(data, INSTS[0])
    assert hist.height == len(days) == 480
    assert hist["close"].null_count() == 0
    assert hist["regime"].drop_nulls().len() > 0
    spans = regime_spans(hist)
    total = sum((e - s).days for s, e in spans.select("start", "end").iter_rows())
    assert total == hist["regime"].drop_nulls().len()  # spans cover every labelled day once
    snap = snapshot_for(data, days[-1])
    assert snap.day == days[-1] and snap.payload["text"].startswith("Mercado (")
    marks = m1_changes(data, INSTS[0])
    kinds = marks["kind"].to_list()
    assert set(kinds) <= {"entrada", "saída"}
    assert all(a != b for a, b in itertools.pairwise(kinds))  # alternate


def test_freshness_flags_stale_assets(tmp_path: Path) -> None:
    write(tmp_path, "BTCUSDT", random_walk(40_000, 1, 0.03))
    write(tmp_path, "ETHUSDT", random_walk(2_000, 2, 0.04)[:400])
    data = load_market(INSTS, root=tmp_path)
    last = max(f.available_time for f in data.features)
    fresh = freshness(data, INSTS, last + timedelta(hours=1))
    assert fresh["status"].to_list() == ["em dia", "atrasado"]
    later = freshness(data, INSTS, last + timedelta(days=3))
    assert later["status"].to_list() == ["atrasado", "atrasado"]
    assert freshness(data, ["BINANCE:SOLUSDT"], last)["status"].to_list() == ["sem dados"]
    early = freshness(data, INSTS[:1], last - timedelta(days=1))
    assert early["status"].to_list() == ["data no futuro (confira o relógio)"]


def test_page_runs_headless(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv(PASSWORD_ENV, raising=False)
    locked = AppTest.from_file(str(DASHBOARD), default_timeout=60).run()
    assert "bloqueado" in locked.error[0].value
    setup_data(tmp_path)
    monkeypatch.setenv(PASSWORD_ENV, "segredo-de-teste")
    app = AppTest.from_file(str(DASHBOARD), default_timeout=60).run()
    app.text_input[0].input("errada").run()
    assert "Senha incorreta" in app.error[0].value
    app.text_input[0].input("segredo-de-teste").run()
    assert not app.exception, app.exception
    assert any("Estado do mercado" in s.value for s in app.subheader)
    assert any(s.value == "Saúde dos dados" for s in app.subheader)
    assert len(app.metric) == 21  # 7 dimensions x (2 assets + market)


def test_cli_ui(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    run = CliRunner()
    monkeypatch.delenv(PASSWORD_ENV, raising=False)
    assert run.invoke(cli.app, ["ui"]).exit_code == 1
    calls: list[list[str]] = []

    def fake_call(cmd: list[str]) -> int:
        calls.append(cmd)
        return 0

    monkeypatch.setattr(cli.subprocess, "call", fake_call)
    monkeypatch.setenv(PASSWORD_ENV, "x")
    out = run.invoke(cli.app, ["ui", "--port", "8600"])
    assert out.exit_code == 0, out.output
    cmd = calls[0]
    assert cmd[cmd.index("--server.address") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--server.port") + 1] == "8600"
