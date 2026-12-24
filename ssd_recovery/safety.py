"""Safety guardrails preventing accidental writes or overwrites to the source SSD."""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from .models import DiskInfo

logger = logging.getLogger("ssd_recovery.safety")

# Forbidden Windows/Linux destructive commands (documentation/guard reference only)
SAFETY_RULES = (
    "Source disks are ALWAYS opened strictly read-only.",
    "Never format, initialize, or partition the source SSD.",
    "Never run CHKDSK or filesystem repair on the source SSD.",
    "Recovered files MUST be saved to a different physical drive.",
    "Existing files at the recovery destination are NEVER overwritten.",
)

TRIM_WARNING_MESSAGE = (
    "IMPORTANT SSD NOTICE: Modern SSDs execute TRIM/DEALLOCATE when a partition or file is deleted. "
    "TRIM-erased blocks return all zeros (0x00) and cannot be recovered by any software. "
    "Disconnect the SSD from unnecessary writes immediately and create a sector-by-sector disk image "
    "on another drive before prolonged analysis."
)


class SafetyViolationError(RuntimeError):
    """Raised whenever an operation would risk modifying the source disk or overwriting data."""


def ensure_read_only_mode(mode: str) -> None:
    """Assert that a requested open mode is strictly read-only."""
    normalized = mode.lower().strip()
    if any(ch in normalized for ch in ("w", "a", "+")):
        raise SafetyViolationError(
            f"Blocked unsafe open mode '{mode}'. Source media must be opened strictly read-only."
        )


def _normalize_device_token(dev: str) -> str:
    return dev.strip().lower().rstrip("\\/")


def _same_mount_or_subpath(dest_path: Path, mount_points: Iterable[str]) -> Optional[str]:
    """Return the mount point if dest_path resides on one of the source disk's mount points."""
    try:
        dest_resolved = os.path.normcase(os.path.realpath(str(dest_path)))
    except OSError:
        dest_resolved = os.path.normcase(os.path.abspath(str(dest_path)))

    for mp in mount_points:
        if not mp:
            continue
        mp_clean = os.path.normcase(os.path.realpath(mp)) if os.path.exists(mp) else os.path.normcase(mp)
        mp_clean = mp_clean.rstrip("\\/")
        if not mp_clean:
            continue
        # On Windows drive root like "c:"
        if sys.platform == "win32" and re.fullmatch(r"[a-z]:", mp_clean):
            if dest_resolved.startswith(mp_clean + "\\") or dest_resolved == mp_clean:
                return mp
        else:
            # Skip "/" unless we specifically know destination is on same Linux block device
            if mp_clean in ("", "/"):
                continue
            if dest_resolved == mp_clean or dest_resolved.startswith(mp_clean + os.sep):
                return mp
    return None


def _get_windows_physical_drive_for_path(path: Path) -> Optional[str]:
    """Map a Windows destination path (e.g. D:\\Recovered) to \\\\.\\PhysicalDriveN."""
    if sys.platform != "win32":
        return None
    drive, _ = os.path.splitdrive(os.path.abspath(str(path)))
    if not drive:
        return None
    volume_path = f"\\\\.\\{drive}"
    try:
        import ctypes
        from ctypes import wintypes

        GENERIC_READ = 0x80000000
        FILE_SHARE_READ = 0x00000001
        FILE_SHARE_WRITE = 0x00000002
        OPEN_EXISTING = 3
        IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000

        class DISK_EXTENT(ctypes.Structure):
            _fields_ = [
                ("DiskNumber", wintypes.DWORD),
                ("StartingOffset", ctypes.c_longlong),
                ("ExtentLength", ctypes.c_longlong),
            ]

        class VOLUME_DISK_EXTENTS(ctypes.Structure):
            _fields_ = [
                ("NumberOfDiskExtents", wintypes.DWORD),
                ("Extents", DISK_EXTENT * 1),
            ]

        handle = ctypes.windll.kernel32.CreateFileW(
            volume_path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
        )
        if handle in (-1, 0, 0xFFFFFFFFFFFFFFFF):
            return None
        try:
            buf = ctypes.create_string_buffer(512)
            returned = wintypes.DWORD(0)
            ok = ctypes.windll.kernel32.DeviceIoControl(
                handle,
                IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS,
                None,
                0,
                buf,
                len(buf),
                ctypes.byref(returned),
                None,
            )
            if ok and returned.value >= ctypes.sizeof(VOLUME_DISK_EXTENTS):
                extents = VOLUME_DISK_EXTENTS.from_buffer_copy(buf)
                if extents.NumberOfDiskExtents >= 1:
                    return f"\\\\.\\PhysicalDrive{extents.Extents[0].DiskNumber}"
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception as exc:
        logger.debug("Could not resolve Windows physical drive for %s: %s", path, exc)
    return None


def _get_linux_block_device_for_path(path: Path) -> Optional[str]:
    """Best-effort mapping of a Linux path to its underlying /dev/<disk> using st_dev."""
    if sys.platform == "win32":
        return None
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        st_dev = os.stat(probe).st_dev
        major, minor = os.major(st_dev), os.minor(st_dev)
        uevent_base = Path("/sys/dev/block") / f"{major}:{minor}"
        if uevent_base.exists():
            resolved = os.path.realpath(str(uevent_base))
            # Parent directory of a partition in sysfs is the whole physical disk
            disk_name = Path(resolved).parent.name
            if Path("/dev", disk_name).exists():
                return f"/dev/{disk_name}"
            part_name = Path(resolved).name
            if Path("/dev", part_name).exists():
                return f"/dev/{part_name}"
    except Exception:
        pass
    return None


def verify_safe_destination(
    source_disk: DiskInfo,
    destination_dir: str | Path,
) -> Tuple[bool, str]:
    """Verify destination is NOT on the same physical device as source_disk.

    Returns (is_safe, explanation_message).
    """
    if not destination_dir:
        return False, "Destination directory is empty."

    dest_path = Path(destination_dir).expanduser()
    try:
        dest_abs = dest_path.resolve(strict=False)
    except OSError:
        dest_abs = dest_path.absolute()

    src_id_norm = _normalize_device_token(source_disk.device_id)

    # Case 1: Source is a disk image file
    if source_disk.is_image:
        try:
            src_file = Path(source_disk.device_id).resolve(strict=False)
            if dest_abs == src_file:
                return False, "Destination cannot be the source disk image file itself."
        except OSError:
            pass
        return True, f"Verified: destination '{dest_abs}' is separate from image '{source_disk.device_id}'."

    # Case 2: Source is a physical disk — check known mount points
    bad_mount = _same_mount_or_subpath(dest_abs, source_disk.mount_points)
    if bad_mount:
        return (
            False,
            f"SAFETY BLOCK: Destination '{dest_abs}' is located on source drive volume '{bad_mount}'. "
            "Choose a DIFFERENT physical drive to prevent overwriting recoverable data.",
        )

    # Case 3: Windows PhysicalDrive mapping check via IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS
    if sys.platform == "win32":
        dest_phys = _get_windows_physical_drive_for_path(dest_abs)
        if dest_phys and _normalize_device_token(dest_phys) == src_id_norm:
            return (
                False,
                f"SAFETY BLOCK: Destination '{dest_abs}' resides on the SAME physical disk "
                f"({dest_phys}) as the source SSD. Select a different physical drive.",
            )
        if dest_phys is None:
            return (
                False,
                f"SAFETY WARNING: Could not confirm the physical disk for '{dest_abs}'. "
                "Please choose a mounted drive letter on a different physical disk.",
            )
        return True, f"Verified: source is {source_disk.device_id}, destination is on {dest_phys}."

    # Case 4: Linux physical block device check
    dest_dev = _get_linux_block_device_for_path(dest_abs)
    if dest_dev and _normalize_device_token(dest_dev) == src_id_norm:
        return (
            False,
            f"SAFETY BLOCK: Destination '{dest_abs}' resides on the SAME physical device ({dest_dev}) "
            "as the source disk.",
        )

    return True, f"Verified: destination '{dest_abs}' appears to be on a different device than '{source_disk.device_id}'."


def verify_safe_image_target(source_disk: DiskInfo, image_output_path: str | Path) -> Tuple[bool, str]:
    """Ensure disk image output file is saved on a different physical device with enough space."""
    target = Path(image_output_path).expanduser().resolve(strict=False)
    is_safe, msg = verify_safe_destination(source_disk, target.parent)
    if not is_safe:
        return False, msg
    if target.exists():
        return (
            False,
            f"Target image file '{target}' already exists. Refusing to overwrite an existing file.",
        )
    # Check free space on destination parent (best effort)
    probe = target.parent
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        st = os.statvfs(probe) if hasattr(os, "statvfs") else None
        if st is not None:
            free_bytes = st.f_bavail * st.f_frsize
            if source_disk.size_bytes > 0 and free_bytes < source_disk.size_bytes:
                return (
                    False,
                    f"Insufficient free space on '{probe}': need {source_disk.size_bytes:,} bytes, "
                    f"only {free_bytes:,} bytes available.",
                )
        elif sys.platform == "win32":
            import shutil
            free_bytes = shutil.disk_usage(str(probe)).free
            if source_disk.size_bytes > 0 and free_bytes < source_disk.size_bytes:
                return (
                    False,
                    f"Insufficient free space on '{probe}': need {source_disk.size_bytes:,} bytes, "
                    f"only {free_bytes:,} bytes available.",
                )
    except OSError as exc:
        logger.debug("Free space check skipped for %s: %s", probe, exc)

    return True, msg


def sanitize_filename(name: str, fallback: str = "recovered_file") -> str:
    """Remove illegal Windows/POSIX characters and prevent path traversal."""
    cleaned = name.replace("\\", "_").replace("/", "_").replace("\x00", "")
    cleaned = re.sub(r'[<>:"|?*]', "_", cleaned)
    cleaned = cleaned.strip(" .")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    reserved = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    stem = Path(cleaned).stem.upper()
    if stem in reserved:
        cleaned = f"_{cleaned}"
    if len(cleaned) > 180:
        suffix = Path(cleaned).suffix[:20]
        cleaned = cleaned[: 180 - len(suffix)] + suffix
    return cleaned


def sanitize_relative_folder(folder_path: str) -> Path:
    """Convert a virtual recovered folder path into a safe relative Path (no '..' or drive roots)."""
    parts = []
    for raw_part in re.split(r"[\\/]+", folder_path or ""):
        part = raw_part.strip()
        if not part or part in (".", ".."):
            continue
        part = sanitize_filename(part, fallback="folder")
        parts.append(part)
    return Path(*parts) if parts else Path()


def get_unique_destination_path(target_path: Path) -> Path:
    """Return a non-existing path so existing recovered files are NEVER overwritten."""
    if not target_path.exists():
        return target_path
    parent = target_path.parent
    stem = target_path.stem
    suffix = target_path.suffix
    counter = 1
    while counter < 1_000_000:
        candidate = parent / f"{stem}_recovered_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1
    raise SafetyViolationError(f"Could not find unique non-overwriting filename for {target_path}")


def is_admin() -> bool:
    """Check whether process has Administrator (Windows) or root (POSIX) privileges."""
    if sys.platform == "win32":
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.geteuid() == 0 if hasattr(os, "geteuid") else False
