"""Windows 10/11 read-only PhysicalDrive access using Win32 ctypes + PowerShell metadata."""

from __future__ import annotations

import ctypes
import json
import logging
import subprocess
import sys
from typing import Dict, List, Optional

from ..models import DiskInfo
from ..safety import SafetyViolationError, is_admin
from .base import ReadOnlyBlockReader

logger = logging.getLogger("ssd_recovery.windows_disk")

# Win32 constants — strictly READ-ONLY access!
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
INVALID_HANDLE_VALUE = -1

IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x000700A0
IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400

BUS_TYPES = {
    0: "Unknown",
    1: "SCSI",
    2: "ATAPI",
    3: "ATA",
    4: "IEEE 1394",
    5: "SSA",
    6: "Fibre Channel",
    7: "USB",
    8: "RAID",
    9: "iSCSI",
    10: "SAS",
    11: "SATA",
    12: "SD",
    13: "MMC",
    14: "Virtual",
    17: "NVMe",
}


class WindowsPhysicalDiskReader(ReadOnlyBlockReader):
    """Strictly read-only Win32 handle reader for \\\\.\\PhysicalDriveN."""

    def __init__(self, device_id: str, size_bytes: int = 0, sector_size: int = 512):
        if sys.platform != "win32":
            raise RuntimeError("WindowsPhysicalDiskReader can only be used on Windows.")
        if not device_id.lower().startswith("\\\\.\\physicaldrive"):
            raise SafetyViolationError(
                f"Refusing to open unexpected device path '{device_id}'. Expected \\\\.\\PhysicalDriveN."
            )

        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.ReadFile.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
        ]
        kernel32.ReadFile.restype = wintypes.BOOL
        kernel32.SetFilePointerEx.argtypes = [
            wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD
        ]
        kernel32.SetFilePointerEx.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        # CRITICAL SAFETY: Only GENERIC_READ is ever requested.
        handle = kernel32.CreateFileW(
            device_id,
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle in (INVALID_HANDLE_VALUE, 0xFFFFFFFFFFFFFFFF, None):
            err = ctypes.GetLastError()
            hint = " Please run SSD MASTER DATA RECOVERY as Administrator." if err == 5 else ""
            raise OSError(err, f"Failed to open {device_id} read-only (Win32 error {err}).{hint}")

        self._kernel32 = kernel32
        self._handle = handle

        geom_size, geom_sector = _query_drive_geometry(handle)
        if size_bytes <= 0:
            size_bytes = geom_size
        if geom_sector >= 512:
            sector_size = geom_sector

        super().__init__(device_id, size_bytes=size_bytes, sector_size=sector_size)
        logger.info("Opened %s strictly READ-ONLY (%d bytes, sector=%d)", device_id, size_bytes, sector_size)

    def _read_raw(self, offset: int, length: int) -> bytes:
        from ctypes import wintypes

        new_pos = ctypes.c_longlong(0)
        ok = self._kernel32.SetFilePointerEx(self._handle, ctypes.c_longlong(offset), ctypes.byref(new_pos), 0)
        if not ok:
            err = ctypes.GetLastError()
            raise OSError(err, f"SetFilePointerEx failed at offset {offset} (error {err})")

        buf = ctypes.create_string_buffer(length)
        bytes_read = wintypes.DWORD(0)
        ok = self._kernel32.ReadFile(self._handle, buf, length, ctypes.byref(bytes_read), None)
        if not ok:
            err = ctypes.GetLastError()
            raise OSError(err, f"ReadFile failed at offset {offset} len {length} (error {err})")
        return buf.raw[: bytes_read.value]

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._kernel32.CloseHandle(self._handle)
                except Exception:
                    pass


def _query_drive_geometry(handle) -> tuple[int, int]:
    """Query disk size and bytes-per-sector via IOCTL_DISK_GET_DRIVE_GEOMETRY_EX."""
    try:
        from ctypes import wintypes

        class DISK_GEOMETRY(ctypes.Structure):
            _fields_ = [
                ("Cylinders", ctypes.c_longlong),
                ("MediaType", wintypes.DWORD),
                ("TracksPerCylinder", wintypes.DWORD),
                ("SectorsPerTrack", wintypes.DWORD),
                ("BytesPerSector", wintypes.DWORD),
            ]

        class DISK_GEOMETRY_EX(ctypes.Structure):
            _fields_ = [
                ("Geometry", DISK_GEOMETRY),
                ("DiskSize", ctypes.c_longlong),
                ("Data", ctypes.c_byte * 1),
            ]

        buf = ctypes.create_string_buffer(256)
        returned = wintypes.DWORD(0)
        ok = ctypes.windll.kernel32.DeviceIoControl(
            handle,
            IOCTL_DISK_GET_DRIVE_GEOMETRY_EX,
            None,
            0,
            buf,
            len(buf),
            ctypes.byref(returned),
            None,
        )
        if ok and returned.value >= ctypes.sizeof(DISK_GEOMETRY_EX):
            geom = DISK_GEOMETRY_EX.from_buffer_copy(buf)
            return int(geom.DiskSize), int(geom.Geometry.BytesPerSector)
    except Exception as exc:
        logger.debug("Geometry query failed: %s", exc)
    return 0, 512


def _query_storage_descriptor(handle) -> Dict[str, object]:
    """Query model, serial number, bus type, and removable flag via IOCTL_STORAGE_QUERY_PROPERTY."""
    info: Dict[str, object] = {}
    try:
        from ctypes import wintypes

        class STORAGE_PROPERTY_QUERY(ctypes.Structure):
            _fields_ = [
                ("PropertyId", wintypes.DWORD),
                ("QueryType", wintypes.DWORD),
                ("AdditionalParameters", ctypes.c_byte * 1),
            ]

        query = STORAGE_PROPERTY_QUERY(0, 0)  # StorageDeviceProperty, PropertyStandardQuery
        out_buf = ctypes.create_string_buffer(4096)
        returned = wintypes.DWORD(0)
        ok = ctypes.windll.kernel32.DeviceIoControl(
            handle,
            IOCTL_STORAGE_QUERY_PROPERTY,
            ctypes.byref(query),
            ctypes.sizeof(query),
            out_buf,
            len(out_buf),
            ctypes.byref(returned),
            None,
        )
        if ok and returned.value >= 36:
            raw = out_buf.raw[: returned.value]

            def _cstr(off: int) -> str:
                if off == 0 or off >= len(raw):
                    return ""
                end = raw.find(b"\x00", off)
                if end == -1:
                    end = len(raw)
                return raw[off:end].decode("ascii", errors="ignore").strip()

            vendor_off = int.from_bytes(raw[12:16], "little")
            product_off = int.from_bytes(raw[16:20], "little")
            serial_off = int.from_bytes(raw[24:28], "little")
            removable = bool(raw[10])
            bus_type = int.from_bytes(raw[28:32], "little")
            vendor = _cstr(vendor_off)
            product = _cstr(product_off)
            info["model"] = f"{vendor} {product}".strip()
            info["serial"] = _cstr(serial_off)
            info["removable"] = removable
            info["interface"] = BUS_TYPES.get(bus_type, "Unknown")
    except Exception as exc:
        logger.debug("Storage descriptor query failed: %s", exc)
    return info


def _enumerate_via_powershell() -> Optional[List[DiskInfo]]:
    """Rich disk enumeration via Windows Storage cmdlets (Get-Disk + Get-Partition + Get-Volume)."""
    ps_script = (
        "$pdMap = @{}; "
        "try { Get-PhysicalDisk -ErrorAction SilentlyContinue | ForEach-Object { "
        "  $pdMap[[string]$_.DeviceId] = $_ "
        "} } catch {}; "
        "Get-Disk | ForEach-Object { "
        "  $d = $_; "
        "  $pd = $pdMap[[string]$d.Number]; "
        "  $mt = [string]$d.MediaType; "
        "  if ((-not $mt -or $mt -eq 'Unspecified') -and $pd -and $pd.MediaType) { $mt = [string]$pd.MediaType }; "
        "  $mps = @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue | "
        "    Where-Object { $_.DriveLetter } | ForEach-Object { ($_.DriveLetter + ':\\') }); "
        "  [PSCustomObject]@{ "
        "    Number = $d.Number; "
        "    Model = $d.FriendlyName; "
        "    Serial = $d.SerialNumber; "
        "    Size = [int64]$d.Size; "
        "    SectorSize = [int]$d.LogicalSectorSize; "
        "    BusType = [string]$d.BusType; "
        "    MediaType = $mt; "
        "    HealthStatus = if ($pd) { [string]$pd.HealthStatus } else { '' }; "
        "    PartitionStyle = [string]$d.PartitionStyle; "
        "    IsSystem = [bool]$d.IsSystem; "
        "    IsBoot = [bool]$d.IsBoot; "
        "    MountPoints = $mps "
        "  } "
        "} | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        parsed = json.loads(proc.stdout.strip())
        items = parsed if isinstance(parsed, list) else [parsed]
        disks: List[DiskInfo] = []
        for item in items:
            num = int(item.get("Number", 0))
            bus = str(item.get("BusType") or "Unknown")
            media = str(item.get("MediaType") or "Unknown")
            if media in ("Unspecified", ""):
                media = "SSD" if bus.upper() in ("NVME", "USB") else "Unknown"
            mps = [str(m) for m in (item.get("MountPoints") or []) if m]
            health = str(item.get("HealthStatus") or "").strip()
            model = str(item.get("Model") or f"PhysicalDrive{num}").strip()
            if health and health.lower() != "healthy":
                model = f"{model} [{health}]"
            disks.append(
                DiskInfo(
                    device_id=f"\\\\.\\PhysicalDrive{num}",
                    model=model,
                    serial=str(item.get("Serial") or "").strip(),
                    interface=bus,
                    media_type=media,
                    size_bytes=int(item.get("Size") or 0),
                    sector_size=max(512, int(item.get("SectorSize") or 512)),
                    is_removable=(bus.upper() == "USB"),
                    is_image=False,
                    is_system=bool(item.get("IsSystem") or item.get("IsBoot")),
                    trim_supported=True if media.upper() == "SSD" else None,
                    partition_scheme=str(item.get("PartitionStyle") or "Unknown"),
                    mount_points=mps,
                )
            )
        return disks
    except Exception as exc:
        logger.debug("PowerShell disk enumeration failed: %s", exc)
        return None


def enumerate_windows_disks() -> List[DiskInfo]:
    """Enumerate all physical SSDs and HDDs on Windows 10/11 (strictly read-only)."""
    ps_disks = _enumerate_via_powershell()
    if ps_disks:
        return ps_disks

    # Fallback: probe \\.\PhysicalDrive0..15 directly via Win32 API
    disks: List[DiskInfo] = []
    if not is_admin():
        logger.warning("Administrator privileges are required to list PhysicalDrive handles via Win32 API.")
    kernel32 = ctypes.windll.kernel32
    for idx in range(16):
        dev = f"\\\\.\\PhysicalDrive{idx}"
        handle = kernel32.CreateFileW(
            dev, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
        )
        if handle in (INVALID_HANDLE_VALUE, 0xFFFFFFFFFFFFFFFF, None):
            continue
        try:
            size, sec = _query_drive_geometry(handle)
            desc = _query_storage_descriptor(handle)
            if size <= 0:
                continue
            disks.append(
                DiskInfo(
                    device_id=dev,
                    model=str(desc.get("model") or f"PhysicalDrive{idx}"),
                    serial=str(desc.get("serial") or ""),
                    interface=str(desc.get("interface") or "Unknown"),
                    media_type="SSD" if desc.get("interface") == "NVMe" else "Unknown",
                    size_bytes=size,
                    sector_size=sec or 512,
                    is_removable=bool(desc.get("removable", False)),
                    is_image=False,
                )
            )
        finally:
            kernel32.CloseHandle(handle)
    return disks
