from __future__ import annotations

import tarfile
from datetime import date
from pathlib import Path

import pytest

from crypto_intel.data import raw_archive
from crypto_intel.data.raw_archive import closed_days, pack_closed_days, pack_day


def make(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_packs_closed_days_losslessly(tmp_path: Path) -> None:
    lines = '{"bids":[["100.0","1"]],"asks":[["101.0","2"]]}\n' * 200
    make(tmp_path, "raw/binance_api/live/depth/2026/12/11/20261211T000000Z.jsonl", lines)
    make(tmp_path, "raw/binance_api/live/depth/2026/12/11/20261211T000100Z.jsonl", lines)
    make(tmp_path, "raw/binance_ws/2026/12/11/20261211T000000Z_1m_ab.json", "x\n")
    today_file = make(tmp_path, "raw/binance_api/live/depth/2026/12/12/20261212T000000Z.jsonl", "y")
    other = make(tmp_path, "raw/binance_api/depth/2026/12/11/kept.json", "z")  # not packed
    assert len(closed_days(tmp_path, date(2026, 12, 12))) == 2
    packed = pack_closed_days(tmp_path, date(2026, 12, 12))
    assert sorted(p.files for p in packed) == [1, 2]
    depth = next(p for p in packed if p.files == 2)
    assert depth.archive == tmp_path / "raw/binance_api/live/depth/2026/12/11.tar.gz"
    assert depth.bytes_after < depth.bytes_before / 5
    assert not (tmp_path / "raw/binance_api/live/depth/2026/12/11").exists()
    assert today_file.exists() and other.exists()
    with tarfile.open(depth.archive, "r:gz") as tar:
        names = sorted(tar.getnames())
        assert names == ["20261211T000000Z.jsonl", "20261211T000100Z.jsonl"]
        handle = tar.extractfile(names[0])
        assert handle is not None and handle.read().decode() == lines
    assert pack_closed_days(tmp_path, date(2026, 12, 12)) == []  # idempotent


def test_never_overwrites_an_archive(tmp_path: Path) -> None:
    make(tmp_path, "raw/binance_ws/2026/12/11/a.json", "a")
    pack_closed_days(tmp_path, date(2026, 12, 12))
    late = make(tmp_path, "raw/binance_ws/2026/12/11/b.json", "b")
    with pytest.raises(FileExistsError):
        pack_closed_days(tmp_path, date(2026, 12, 12))
    assert late.exists()


def test_failed_check_keeps_originals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = make(tmp_path, "raw/binance_ws/2026/12/11/a.json", "a")

    def wrong(data: bytes) -> str:
        return "wrong"

    monkeypatch.setattr(raw_archive, "_digest", wrong)
    with pytest.raises(RuntimeError, match="nada foi apagado"):
        pack_day(original.parent)
    assert original.exists()
    assert not (original.parent.parent / "11.tar.gz").exists()


def test_cli_compact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner  # noqa: PLC0415

    from crypto_intel.interfaces import cli  # noqa: PLC0415

    monkeypatch.setenv("CI_DATA_DIR", str(tmp_path))
    run = CliRunner()
    assert "Nada para compactar" in run.invoke(cli.app, ["live", "compact"]).output
    make(tmp_path, "raw/binance_ws/2020/01/01/a.json", "a" * 10_000)
    out = run.invoke(cli.app, ["live", "compact"])
    assert out.exit_code == 0, out.output
    assert "Pastas de dia compactadas: 1  arquivos: 1" in out.output and "economia de" in out.output
