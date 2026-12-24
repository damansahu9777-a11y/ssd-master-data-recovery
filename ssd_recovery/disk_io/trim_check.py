"""Read-only SSD TRIM status investigation helper (Windows fsutil / PowerShell + Linux lsblk)."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from dataclasses import dataclass, field
from typing import List, Optional

from ..models import DiskInfo

logger = logging.getLogger("ssd_recovery.trim_check")


@dataclass
class TrimStatusReport:
    disk_id: str
    os_trim_enabled: Optional[bool]  # None if unknown/inaccessible
    device_advertises_trim: Optional[bool]
    connection_note: str
    summary: str
    details: List[str] = field(default_factory=list)


def check_trim_status(disk: Optional[DiskInfo] = None) -> TrimStatusReport:
    """Inspect OS and device TRIM/DEALLOCATE state strictly read-only.

    Never modifies any OS setting or sends TRIM/write commands to the SSD.
    """
    disk_id = disk.device_id if disk else "System"
    iface = (disk.interface if disk else "").upper()
    conn_note = (
        "USB bridge/enclosure detected: Windows often cannot directly query USB SSD TRIM state, "
        "though modern UAS/NVMe-USB bridges may pass TRIM/UNMAP commands through."
        if "USB" in iface
        else "Direct bus (SATA/NVMe) or disk image."
    )

    if disk and disk.is_image:
        return TrimStatusReport(
            disk_id=disk_id,
            os_trim_enabled=None,
            device_advertises_trim=None,
            connection_note="Disk image (.img/.dd) — hardware TRIM state is not stored inside a raw image.",
            summary="Check zeroed-block ratio in scan report to spot likely TRIM-erased regions.",
            details=[
                "If large contiguous areas read as 0x00, those blocks were likely TRIM-erased or wiped before imaging.",
                "TRIM-erased (0x00) blocks cannot be recovered by any software.",
            ],
        )

    if sys.platform == "win32":
        return _check_windows_trim(disk_id, conn_note)
    return _check_linux_trim(disk_id, conn_note)


def _check_windows_trim(disk_id: str, conn_note: str) -> TrimStatusReport:
    details: List[str] = []
    os_trim: Optional[bool] = None

    # Read-only query: DisableDeleteNotify = 0 means TRIM IS ENABLED in Windows!
    try:
        proc = subprocess.run(
            ["fsutil", "behavior", "query", "DisableDeleteNotify"],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (proc.stdout or "").strip()
        if out:
            details.append(f"fsutil: {out}")
            if "NTFS DisableDeleteNotify = 0" in out or "DisableDeleteNotify = 0" in out:
                os_trim = True
            elif "DisableDeleteNotify = 1" in out:
                os_trim = False
    except Exception as exc:
        logger.debug("fsutil TRIM check skipped: %s", exc)
        details.append(f"fsutil unavailable: {exc}")

    summary = (
        "Windows NTFS TRIM is ENABLED (deleted/formatted SSD blocks may be zeroed automatically)."
        if os_trim is True
        else (
            "Windows NTFS TRIM appears DISABLED (better chance that old blocks were not immediately zeroed)."
            if os_trim is False
            else "Could not determine Windows TRIM status (run as Administrator for fsutil query)."
        )
    )
    details.append(conn_note)
    details.append("Note: This check is strictly read-only and never changes TRIM settings.")
    return TrimStatusReport(
        disk_id=disk_id,
        os_trim_enabled=os_trim,
        device_advertises_trim=None,
        connection_note=conn_note,
        summary=summary,
        details=details,
    )


def _check_linux_trim(disk_id: str, conn_note: str) -> TrimStatusReport:
    details: List[str] = []
    dev_trim: Optional[bool] = None
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-o", "PATH,ROTA,DISC-MAX,DISC-GRAN,TRAN"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            for dev in data.get("blockdevices", []):
                if dev.get("path") == disk_id:
                    disc_max = str(dev.get("disc-max") or "0B")
                    dev_trim = disc_max not in ("0B", "0", "")
                    details.append(f"lsblk discard max: {disc_max}, gran: {dev.get('disc-gran')}, tran: {dev.get('tran')}")
                    break
    except Exception as exc:
        logger.debug("lsblk TRIM check skipped: %s", exc)

    summary = (
        "Device advertises TRIM/DISCARD support."
        if dev_trim is True
        else (
            "Device does not advertise TRIM/DISCARD support."
            if dev_trim is False
            else "TRIM status unavailable for this device."
        )
    )
    details.append(conn_note)
    return TrimStatusReport(
        disk_id=disk_id,
        os_trim_enabled=None,
        device_advertises_trim=dev_trim,
        connection_note=conn_note,
        summary=summary,
        details=details,
    )
