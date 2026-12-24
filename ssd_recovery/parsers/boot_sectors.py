"""Strict boot sector (VBR) validators for NTFS, FAT32, and exFAT (primary & backup)."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional

from ..disk_io import ReadOnlyBlockReader


@dataclass
class BootSectorInfo:
    filesystem: str        # NTFS, FAT32, exFAT
    start_offset: int
    size_bytes: int
    sector_size: int
    cluster_size: int
    mft_offset: Optional[int] = None
    label: str = ""
    confidence: int = 90
    evidence: str = "Primary Boot Sector"


def _is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def parse_ntfs_boot_sector(
    sector: bytes, sector_offset: int, disk_size: int, is_backup: bool = False
) -> Optional[BootSectorInfo]:
    """Validate an NTFS boot sector (512 bytes)."""
    if len(sector) < 512:
        return None
    if sector[3:11] != b"NTFS    ":
        return None
    if sector[510:512] != b"\x55\xaa":
        return None

    bytes_per_sector = struct.unpack_from("<H", sector, 0x0B)[0]
    sectors_per_cluster = struct.unpack_from("<B", sector, 0x0D)[0]
    if not _is_power_of_two(bytes_per_sector) or not (512 <= bytes_per_sector <= 4096):
        return None

    # Reserved sectors must be 0 in NTFS
    reserved = struct.unpack_from("<H", sector, 0x0E)[0]
    if reserved != 0:
        return None

    # Decode cluster size (handles values > 128 as 2**(-val))
    if sectors_per_cluster == 0:
        return None
    if sectors_per_cluster <= 128:
        if not _is_power_of_two(sectors_per_cluster):
            return None
        cluster_size = bytes_per_sector * sectors_per_cluster
    else:
        shift = 256 - sectors_per_cluster
        if shift > 24:
            return None
        cluster_size = 1 << shift

    if not (512 <= cluster_size <= 2 * 1024 * 1024):
        return None

    total_sectors = struct.unpack_from("<Q", sector, 0x28)[0]
    mft_cluster = struct.unpack_from("<Q", sector, 0x30)[0]
    if total_sectors < 16 or total_sectors > (1 << 50):
        return None

    size_bytes = (total_sectors + 1) * bytes_per_sector
    if is_backup:
        # Backup boot sector sits at the LAST sector of the NTFS volume!
        start_offset = sector_offset - (total_sectors * bytes_per_sector)
        if start_offset < 0:
            return None
    else:
        start_offset = sector_offset

    if disk_size > 0 and start_offset + (total_sectors * bytes_per_sector) > disk_size + bytes_per_sector * 16:
        # Slightly oversized BPB can happen on truncated test images; still reject absurd values
        if size_bytes > disk_size * 2:
            return None

    mft_offset = start_offset + (mft_cluster * cluster_size)
    if disk_size > 0 and mft_offset >= disk_size:
        return None

    return BootSectorInfo(
        filesystem="NTFS",
        start_offset=start_offset,
        size_bytes=min(size_bytes, disk_size - start_offset) if disk_size > 0 else size_bytes,
        sector_size=bytes_per_sector,
        cluster_size=cluster_size,
        mft_offset=mft_offset,
        confidence=92 if not is_backup else 88,
        evidence="Backup Boot Sector (End of Volume)" if is_backup else "Primary Boot Sector",
    )


def parse_fat32_boot_sector(
    sector: bytes, sector_offset: int, disk_size: int, is_backup: bool = False
) -> Optional[BootSectorInfo]:
    """Validate a FAT32 boot sector (512 bytes)."""
    if len(sector) < 512:
        return None
    if sector[510:512] != b"\x55\xaa":
        return None
    # Jump instruction check
    if sector[0] not in (0xEB, 0xE9):
        return None
    # FAT32 signature at 0x52
    fs_type = sector[0x52:0x5A]
    if fs_type != b"FAT32   ":
        return None

    bytes_per_sector = struct.unpack_from("<H", sector, 0x0B)[0]
    sectors_per_cluster = struct.unpack_from("<B", sector, 0x0D)[0]
    reserved_sectors = struct.unpack_from("<H", sector, 0x0E)[0]
    num_fats = struct.unpack_from("<B", sector, 0x10)[0]
    root_entry_count = struct.unpack_from("<H", sector, 0x11)[0]
    fat_size_16 = struct.unpack_from("<H", sector, 0x16)[0]
    total_sectors_16 = struct.unpack_from("<H", sector, 0x13)[0]
    total_sectors_32 = struct.unpack_from("<I", sector, 0x20)[0]
    fat_size_32 = struct.unpack_from("<I", sector, 0x24)[0]
    root_cluster = struct.unpack_from("<I", sector, 0x2C)[0]
    backup_boot_sector = struct.unpack_from("<H", sector, 0x32)[0]

    if not _is_power_of_two(bytes_per_sector) or not (512 <= bytes_per_sector <= 4096):
        return None
    if not _is_power_of_two(sectors_per_cluster) or sectors_per_cluster > 128:
        return None
    if num_fats not in (1, 2) or reserved_sectors == 0:
        return None
    if root_entry_count != 0 or fat_size_16 != 0 or total_sectors_16 != 0:
        return None
    if total_sectors_32 < 65536 or fat_size_32 == 0 or root_cluster < 2:
        return None

    # Check extended boot signature (0x29)
    label = ""
    if sector[0x42] == 0x29:
        label = sector[0x47:0x52].decode("ascii", errors="ignore").strip()
        if label.upper() == "NO NAME":
            label = ""

    size_bytes = total_sectors_32 * bytes_per_sector
    if is_backup:
        bsec = backup_boot_sector if 1 <= backup_boot_sector <= 32 else 6
        start_offset = sector_offset - bsec * bytes_per_sector
        if start_offset < 0:
            return None
    else:
        start_offset = sector_offset

    if disk_size > 0 and size_bytes > disk_size * 2:
        return None

    return BootSectorInfo(
        filesystem="FAT32",
        start_offset=start_offset,
        size_bytes=min(size_bytes, disk_size - start_offset) if disk_size > 0 else size_bytes,
        sector_size=bytes_per_sector,
        cluster_size=bytes_per_sector * sectors_per_cluster,
        label=label,
        confidence=90 if not is_backup else 82,
        evidence="Backup FAT32 Boot Sector" if is_backup else "Primary Boot Sector",
    )


def parse_exfat_boot_sector(
    sector: bytes, sector_offset: int, disk_size: int, is_backup: bool = False
) -> Optional[BootSectorInfo]:
    """Validate an exFAT Volume Boot Record (sector 0 or backup at +12)."""
    if len(sector) < 512:
        return None
    if sector[3:11] != b"EXFAT   ":
        return None
    if sector[510:512] != b"\x55\xaa":
        return None
    # Bytes 11..63 must be zero in exFAT spec
    if sector[11:64] != b"\x00" * 53:
        return None

    volume_length = struct.unpack_from("<Q", sector, 72)[0]
    fat_offset = struct.unpack_from("<I", sector, 80)[0]
    fat_length = struct.unpack_from("<I", sector, 84)[0]
    cluster_heap_offset = struct.unpack_from("<I", sector, 88)[0]
    cluster_count = struct.unpack_from("<I", sector, 92)[0]
    first_cluster_root = struct.unpack_from("<I", sector, 96)[0]
    bps_shift = sector[108]
    spc_shift = sector[109]
    num_fats = sector[110]

    if not (9 <= bps_shift <= 12):  # 512..4096
        return None
    if spc_shift > 25 or (bps_shift + spc_shift) > 25:
        return None
    if num_fats not in (1, 2):
        return None
    if fat_offset == 0 or fat_length == 0 or cluster_heap_offset <= fat_offset:
        return None
    if cluster_count == 0 or first_cluster_root < 2:
        return None

    sector_size = 1 << bps_shift
    cluster_size = 1 << (bps_shift + spc_shift)
    size_bytes = volume_length * sector_size

    if is_backup:
        start_offset = sector_offset - 12 * sector_size
        if start_offset < 0:
            return None
    else:
        start_offset = sector_offset

    if disk_size > 0 and size_bytes > disk_size * 2:
        return None

    return BootSectorInfo(
        filesystem="exFAT",
        start_offset=start_offset,
        size_bytes=min(size_bytes, disk_size - start_offset) if disk_size > 0 else size_bytes,
        sector_size=sector_size,
        cluster_size=cluster_size,
        confidence=92 if not is_backup else 85,
        evidence="Backup exFAT VBR (+12)" if is_backup else "Primary Boot Sector",
    )


def probe_filesystem_at(reader: ReadOnlyBlockReader, offset: int) -> Optional[BootSectorInfo]:
    """Probe offset for an NTFS, exFAT, or FAT32 boot sector."""
    sector = reader.read_at(offset, 512)
    if len(sector) < 512:
        return None
    for parser in (parse_ntfs_boot_sector, parse_exfat_boot_sector, parse_fat32_boot_sector):
        info = parser(sector, offset, reader.size_bytes, is_backup=False)
        if info is not None:
            return info
    return None
