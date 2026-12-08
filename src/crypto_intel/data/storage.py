"""File storage helpers: atomic writes, SHA-256 and manifests.

Rules (ADR-0003):
- ``raw/`` is write-once: a file that already exists is never modified.
- Writes are atomic: a partially written file is never visible under its final name.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_DATA_DIR = Path("data")
DATA_DIR_ENV = "CI_DATA_DIR"


class RawFileExistsError(FileExistsError):
    """Raised when trying to overwrite an immutable raw file with different content."""


def data_dir() -> Path:
    """Root data directory (env ``CI_DATA_DIR`` or ``./data``)."""
    return Path(os.environ.get(DATA_DIR_ENV, str(DEFAULT_DATA_DIR)))


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write(path: Path, writer: Callable[[Path], object]) -> None:
    """Call ``writer(tmp_path)`` and then atomically move the result to ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        writer(tmp)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    atomic_write(path, lambda tmp: tmp.write_bytes(payload))


def write_raw_once(path: Path, payload: bytes) -> bool:
    """Write an immutable raw file. Returns True if written, False if identical file existed."""
    if path.exists():
        if sha256_file(path) == sha256_bytes(payload):
            return False
        raise RawFileExistsError(f"raw file already exists with different content: {path}")
    atomic_write_bytes(path, payload)
    return True


_MANIFEST_LOCK = threading.Lock()


def update_manifest(manifest_path: Path, file_path: Path, extra: dict[str, Any]) -> None:
    """Record ``file_path`` (relative to the manifest dir) with its SHA-256 in a JSON manifest.

    Read-modify-write is serialized with a lock, so parallel downloads never lose entries.
    Keep manifests small (one per folder): each update rewrites the whole file.
    """
    digest = sha256_file(file_path)
    key = file_path.relative_to(manifest_path.parent).as_posix()
    with _MANIFEST_LOCK:
        manifest: dict[str, Any] = {}
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest[key] = {"sha256": digest, **extra}
        payload = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
        atomic_write_bytes(manifest_path, payload)
