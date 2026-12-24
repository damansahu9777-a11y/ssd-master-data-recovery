"""Read-only Linux block device enumeration and reader (for cross-platform dev/testing)."""

from __future__ import annotations

import json
import logging
import os
import subprocess
from typing import List

from ..models import DiskInfo
from ..safety import ensure_read_only_mode
from .base import ReadOnlyBlockReader

logger = logging.getLogger("ssd_recovery.linux_disk")


class LinuxBlockReader(ReadOnlyBlockReader):
    """Strictly read-only reader for /dev/<block_device>."""

    def __init__(self, device_id: str, size_bytes: int = 0, sector_size: int = 512):
        ensure_read_only_mode("rb")
        self._fp = open(device_id, "rb", buffering=0)
        if size_bytes <= 0:
            self._fp.seek(0, os.SEEK_END)
            size_bytes = self._fp.tell()
            self._fp.seek(0, os.SEEK_SET)
        super().__init__(device_id, size_bytes=size_bytes, sector_size=sector_size)

    def _read_raw(self, offset: int, length: int) -> bytes:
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


def enumerate_linux_disks() -> List[DiskInfo]:
    """Enumerate connected physical disks on Linux using lsblk JSON."""
    disks: List[DiskInfo] = []
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,ROTA,TRAN,RM,MOUNTPOINT,LOG-SEC,PHY-SEC"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return disks
        data = json.loads(proc.stdout)
        for dev in data.get("blockdevices", []):
            if dev.get("type") != "disk":
                continue
            name = dev.get("name", "")
            if name.startswith("loop") or name.startswith("ram"):
                continue
            size = int(dev.get("size") or 0)
            if size <= 0:
                continue
            rota = dev.get("rota")
            media = "HDD" if rota in (True, 1, "1") else "SSD"
            mps: List[str] = []
            if dev.get("mountpoint"):
                mps.append(dev["mountpoint"])
            for child in dev.get("children") or []:
                if child.get("mountpoint"):
                    mps.append(child["mountpoint"])
            is_system = "/" in mps
            tran = str(dev.get("tran") or "Unknown").upper()
            log_sec = max(512, int(dev.get("log-sec") or 512))
            phys_sec = max(log_sec, int(dev.get("phy-sec") or log_sec))
            disks.append(
                DiskInfo(
                    device_id=str(dev.get("path") or f"/dev/{name}"),
                    model=str(dev.get("model") or name).strip(),
                    serial=str(dev.get("serial") or "").strip(),
                    interface=tran,
                    media_type=media,
                    size_bytes=size,
                    sector_size=log_sec,
                    physical_sector_size=phys_sec,
                    is_removable=bool(dev.get("rm")),
                    is_image=False,
                    is_system=is_system,
                    trim_supported=(media == "SSD"),
                    usb_bridge_note=("USB bridge may mask direct TRIM/SMART queries." if tran == "USB" else ""),
                    mount_points=mps,
                )
            )
    except Exception as exc:
        logger.debug("lsblk enumeration failed: %s", exc)
    return disks
