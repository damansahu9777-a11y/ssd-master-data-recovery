"""Read-only block reader abstractions, bad-sector tracking, and TRIM/zero helpers."""

from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List, Optional, Tuple

logger = logging.getLogger("ssd_recovery.disk_io")


@dataclass
class BadSectorEntry:
    offset: int
    length: int
    error: str


def is_all_zero(buf: bytes) -> bool:
    """Fast check whether a byte buffer is entirely 0x00 (common for TRIM-erased SSD blocks)."""
    if not buf:
        return True
    # Using int.from_bytes or comparing against zero bytes is very fast in CPython
    return buf == bytes(len(buf))


def is_all_ff(buf: bytes) -> bool:
    """Check whether a byte buffer is entirely 0xFF (some NAND/controller erase patterns)."""
    if not buf:
        return True
    return buf == b"\xff" * len(buf)


def is_erased_block(buf: bytes) -> bool:
    return is_all_zero(buf) or is_all_ff(buf)


def zero_ratio(buf: bytes, block_size: int = 4096) -> float:
    """Compute fraction of 4KB blocks in buf that are completely zero/erased."""
    if not buf:
        return 1.0
    total_blocks = 0
    erased_blocks = 0
    for i in range(0, len(buf), block_size):
        chunk = buf[i : i + block_size]
        total_blocks += 1
        if is_all_zero(chunk):
            erased_blocks += 1
    return erased_blocks / max(1, total_blocks)


class ReadOnlyBlockReader(ABC):
    """Thread-safe strictly read-only random-access reader for physical disks or images."""

    def __init__(self, device_id: str, size_bytes: int, sector_size: int = 512):
        self.device_id = device_id
        self.size_bytes = size_bytes
        self.sector_size = max(512, sector_size)
        self._lock = threading.RLock()
        self.bad_sectors: List[BadSectorEntry] = []
        self._closed = False

    @abstractmethod
    def _read_raw(self, offset: int, length: int) -> bytes:
        """Read exactly up to length bytes starting at offset. May raise OSError."""

    @abstractmethod
    def close(self) -> None:
        """Release underlying OS handle."""

    def __enter__(self) -> "ReadOnlyBlockReader":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def read_at(self, offset: int, length: int, allow_bad_sectors: bool = True) -> bytes:
        """Read bytes with automatic sector alignment and resilient bad-sector handling."""
        if self._closed:
            raise OSError(f"Reader for {self.device_id} is closed.")
        if offset < 0 or length <= 0:
            return b""
        if self.size_bytes > 0 and offset >= self.size_bytes:
            return b""
        if self.size_bytes > 0:
            length = min(length, self.size_bytes - offset)

        with self._lock:
            try:
                return self._read_aligned(offset, length)
            except OSError as exc:
                if not allow_bad_sectors:
                    raise
                return self._read_resilient(offset, length, str(exc))

    def _read_aligned(self, offset: int, length: int) -> bytes:
        """Align reads to sector boundaries for Windows PhysicalDrive compatibility."""
        sec = self.sector_size
        aligned_start = (offset // sec) * sec
        pad_front = offset - aligned_start
        total_needed = pad_front + length
        aligned_len = ((total_needed + sec - 1) // sec) * sec
        if self.size_bytes > 0 and aligned_start + aligned_len > self.size_bytes:
            # Clamp while keeping alignment if disk size is multiple of sector_size
            remaining = self.size_bytes - aligned_start
            aligned_len = max(sec, ((remaining + sec - 1) // sec) * sec)
            if self.size_bytes % sec != 0:
                aligned_len = remaining

        raw = self._read_raw(aligned_start, aligned_len)
        if not raw:
            return b""
        return raw[pad_front : pad_front + length]

    def _read_resilient(self, offset: int, length: int, initial_err: str) -> bytes:
        """Recursively bisect unreadable regions down to sector granularity."""
        sec = self.sector_size
        if length <= sec:
            # Retry once on single bad sector
            try:
                return self._read_aligned(offset, length)
            except OSError as exc:
                err_msg = str(exc) or initial_err
                logger.warning("Bad sector at offset %d (%d bytes): %s", offset, length, err_msg)
                self.bad_sectors.append(BadSectorEntry(offset=offset, length=length, error=err_msg))
                return b"\x00" * length

        # Bisect aligned on sector boundary
        mid = ((length // 2) // sec) * sec
        if mid <= 0:
            mid = sec
        left = self.read_at(offset, mid, allow_bad_sectors=True)
        right = self.read_at(offset + mid, length - mid, allow_bad_sectors=True)
        return left + right

    def is_sector_bad(self, offset: int, length: int) -> bool:
        end = offset + length
        for entry in self.bad_sectors:
            if entry.offset < end and (entry.offset + entry.length) > offset:
                return True
        return False

    def get_bad_sector_tuples(self) -> List[Tuple[int, int, str]]:
        return [(b.offset, b.length, b.error) for b in self.bad_sectors]
