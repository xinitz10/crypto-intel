"""Pack closed days of high-volume raw files into one ``.tar.gz`` per day.

The live recorder writes one small JSONL file per minute and dataset (and the WebSocket
one per batch), about 1,3 GB every 3 days. Raw files are the audit trail and stay
immutable: a day is packed losslessly, every member is read back and compared byte for
byte (SHA-256) with the original, and only then are the loose files removed. Nothing is
lost; ``tar -xzf`` restores the exact files.

Only ``raw/binance_api/live`` and ``raw/binance_ws`` are packed: other raw folders are
read by the code as loose files (cost calibration, exchange rules).
"""

from __future__ import annotations

import hashlib
import re
import tarfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from crypto_intel.data.storage import atomic_write, sha256_file

PACKED_ROOTS = (("binance_api", "live"), ("binance_ws",))
_DAY = re.compile(r"^\d{4}/\d{2}/\d{2}$")


@dataclass(frozen=True)
class PackedDay:
    folder: Path
    archive: Path
    files: int
    bytes_before: int
    bytes_after: int


def closed_days(root: Path, today: date) -> list[Path]:
    """Day folders (YYYY/MM/DD) under the packed roots, strictly before ``today``."""
    out: list[Path] = []
    for parts in PACKED_ROOTS:
        base = root.joinpath("raw", *parts)
        if not base.is_dir():
            continue
        for folder in base.rglob("*"):
            if not folder.is_dir():
                continue
            rel = "/".join(folder.relative_to(base).parts[-3:])
            if not _DAY.match(rel):
                continue
            y, m, d = (int(x) for x in rel.split("/"))
            if date(y, m, d) < today:
                out.append(folder)
    return sorted(out)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pack_day(folder: Path) -> PackedDay | None:
    """Pack ``folder`` into ``<DD>.tar.gz`` next to it; None if there is nothing to do.

    Raises if the archive already exists while loose files remain (never overwrites) or
    if the read-back check fails (the loose files are then kept).
    """
    files = sorted(p for p in folder.rglob("*") if p.is_file() and not p.name.startswith("."))
    if not files:
        return None
    archive = folder.parent / f"{folder.name}.tar.gz"
    if archive.exists():
        raise FileExistsError(f"já existe {archive} e ainda há arquivos soltos em {folder}")
    expected = {p.relative_to(folder).as_posix(): sha256_file(p) for p in files}

    def write(tmp: Path) -> None:
        with tarfile.open(tmp, "w:gz", compresslevel=6) as tar:
            for p in files:
                tar.add(p, arcname=p.relative_to(folder).as_posix(), recursive=False)
        found: dict[str, str] = {}
        with tarfile.open(tmp, "r:gz") as tar:
            for member in tar.getmembers():
                handle = tar.extractfile(member)
                if handle is not None:
                    found[member.name] = _digest(handle.read())
        if found != expected:
            raise RuntimeError(f"conferência falhou para {folder}: nada foi apagado")

    atomic_write(archive, write)
    before = sum(p.stat().st_size for p in files)
    for p in files:
        p.unlink()
    for sub in sorted((d for d in folder.rglob("*") if d.is_dir()), reverse=True):
        sub.rmdir()
    folder.rmdir()
    return PackedDay(folder, archive, len(files), before, archive.stat().st_size)


def pack_closed_days(root: Path, today: date) -> list[PackedDay]:
    return [r for f in closed_days(root, today) if (r := pack_day(f)) is not None]
