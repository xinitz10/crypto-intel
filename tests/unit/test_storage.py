import json
from pathlib import Path

import pytest

from crypto_intel.data.storage import (
    RawFileExistsError,
    atomic_write,
    sha256_bytes,
    update_manifest,
    write_raw_once,
)


def test_write_raw_once_is_idempotent(tmp_path: Path) -> None:
    target = tmp_path / "raw" / "a.zip"
    assert write_raw_once(target, b"abc") is True
    assert write_raw_once(target, b"abc") is False
    assert target.read_bytes() == b"abc"


def test_raw_files_are_immutable(tmp_path: Path) -> None:
    target = tmp_path / "a.zip"
    write_raw_once(target, b"abc")
    with pytest.raises(RawFileExistsError):
        write_raw_once(target, b"different")
    assert target.read_bytes() == b"abc"


def test_atomic_write_leaves_nothing_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "out.parquet"

    def failing_writer(tmp: Path) -> None:
        tmp.write_bytes(b"partial")
        raise RuntimeError("disk full")

    with pytest.raises(RuntimeError):
        atomic_write(target, failing_writer)
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_manifest_records_sha256(tmp_path: Path) -> None:
    file_path = tmp_path / "raw" / "x.zip"
    write_raw_once(file_path, b"hello")
    manifest = tmp_path / "raw" / "manifest.json"
    update_manifest(manifest, file_path, {"source_url": "https://example"})
    data = json.loads(manifest.read_text())
    assert data["x.zip"]["sha256"] == sha256_bytes(b"hello")
