"""Cross-platform read-only disk enumeration and reader factory."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List

from ..models import DiskInfo
from .base import ReadOnlyBlockReader, is_all_ff, is_all_zero, is_erased_block, zero_ratio
from .image_reader import ImageDiskReader, inspect_image_file
from .trim_check import TrimStatusReport, check_trim_status


def enumerate_disks() -> List[DiskInfo]:
    """Enumerate all physical SSDs and HDDs on the current OS."""
    if sys.platform == "win32":
        from .windows_disk import enumerate_windows_disks
        return enumerate_windows_disks()
    from .linux_disk import enumerate_linux_disks
    return enumerate_linux_disks()


def open_disk_readonly(disk: DiskInfo) -> ReadOnlyBlockReader:
    """Open a DiskInfo (physical disk or disk image) strictly in read-only mode."""
    if disk.is_image or Path(disk.device_id).is_file():
        return ImageDiskReader(disk.device_id, sector_size=disk.sector_size)
    if sys.platform == "win32":
        from .windows_disk import WindowsPhysicalDiskReader
        return WindowsPhysicalDiskReader(disk.device_id, size_bytes=disk.size_bytes, sector_size=disk.sector_size)
    from .linux_disk import LinuxBlockReader
    return LinuxBlockReader(disk.device_id, size_bytes=disk.size_bytes, sector_size=disk.sector_size)


__all__ = [
    "ReadOnlyBlockReader",
    "ImageDiskReader",
    "enumerate_disks",
    "open_disk_readonly",
    "inspect_image_file",
    "is_all_zero",
    "is_all_ff",
    "is_erased_block",
    "zero_ratio",
    "TrimStatusReport",
    "check_trim_status",
]
