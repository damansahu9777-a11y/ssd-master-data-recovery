"""Read-only disk image reader (.img, .dd, .raw, .bin) with optional bad-sector simulation."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Iterable, Optional, Set, Tuple

from ..models import DiskInfo
from ..safety import ensure_read_only_mode
from .base import ReadOnlyBlockReader


class ImageDiskReader(ReadOnlyBlockReader):
    """Strictly read-only reader for raw disk images."""

    def __init__(
        self,
        image_path: str | Path,
        sector_size: int = 512,
        simulated_bad_ranges: Optional[Iterable[Tuple[int, int]]] = None,
    ):
        path = Path(image_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Disk image not found: {path}")
        ensure_read_only_mode("rb")
        self._fp = open(path, "rb")
        size = os.fstat(self._fp.fileno()).st_size
        super().__init__(str(path), size_bytes=size, sector_size=sector_size)
        self._sim_bad: Set[Tuple[int, int]] = set(simulated_bad_ranges or [])

    def _read_raw(self, offset: int, length: int) -> bytes:
        if self._sim_bad:
            end = offset + length
            for bad_start, bad_len in self._sim_bad:
                if bad_start < end and (bad_start + bad_len) > offset:
                    raise OSError(errno.EIO, f"Simulated I/O read error (bad sector) at offset {bad_start}")
        self._fp.seek(offset, os.SEEK_SET)
        return self._fp.read(length)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._fp.close()
                except OSError:
                    pass


def inspect_image_file(image_path: str | Path, sector_size: int = 512) -> DiskInfo:
    """Create a DiskInfo object for a raw disk image file."""
    path = Path(image_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Disk image not found: {path}")
    size = path.stat().st_size
    return DiskInfo(
        device_id=str(path),
        model=path.name,
        serial="DISK-IMAGE",
        interface="Image",
        media_type="Disk Image",
        size_bytes=size,
        sector_size=sector_size,
        is_removable=False,
        is_image=True,
        is_system=False,
        trim_supported=None,
    )
