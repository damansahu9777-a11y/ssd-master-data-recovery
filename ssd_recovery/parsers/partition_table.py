"""MBR, EBR (Extended), and GPT (Primary + Backup with CRC32) partition table parser."""

from __future__ import annotations

import logging
import struct
import uuid
import zlib
from typing import List, Optional, Tuple

from ..disk_io import ReadOnlyBlockReader
from ..models import PartitionInfo
from .boot_sectors import probe_filesystem_at

logger = logging.getLogger("ssd_recovery.partition_table")

MBR_TYPE_NAMES = {
    0x00: "Empty",
    0x01: "FAT12",
    0x04: "FAT16 (<32MB)",
    0x05: "Extended (CHS)",
    0x06: "FAT16B",
    0x07: "NTFS / exFAT",
    0x0B: "FAT32 (CHS)",
    0x0C: "FAT32 (LBA)",
    0x0E: "FAT16 (LBA)",
    0x0F: "Extended (LBA)",
    0x27: "Windows Recovery",
    0x42: "Dynamic Disk (LDM)",
    0x82: "Linux Swap",
    0x83: "Linux Filesystem",
    0x8E: "Linux LVM",
    0xEE: "GPT Protective MBR",
    0xEF: "EFI System",
}

GPT_TYPE_GUIDS = {
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Microsoft Basic Data (NTFS/FAT/exFAT)",
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI System Partition",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Microsoft Reserved (MSR)",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Windows Recovery Environment",
    "5808c8aa-7e8f-42e0-85d2-e1e90434cfb3": "LDM Metadata",
    "af9b60a0-1431-4f62-bc68-3311714a69ad": "LDM Data",
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux Filesystem",
    "48465300-0000-11aa-aa11-00306543ecac": "Apple HFS+",
    "7c3457ef-0000-11aa-aa11-00306543ecac": "Apple APFS",
}


def _decode_gpt_guid(raw: bytes) -> str:
    return str(uuid.UUID(bytes_le=raw)).lower()


def _parse_gpt_header(
    reader: ReadOnlyBlockReader, header_lba: int
) -> Optional[Tuple[int, int, int, bytes, bool]]:
    """Return (entries_lba, num_entries, entry_size, entries_bytes, header_crc_ok) or None."""
    sec = reader.sector_size
    hdr = reader.read_at(header_lba * sec, sec)
    if len(hdr) < 92 or hdr[0:8] != b"EFI PART":
        return None
    header_size = struct.unpack_from("<I", hdr, 12)[0]
    if header_size < 92 or header_size > sec:
        return None
    stored_crc = struct.unpack_from("<I", hdr, 16)[0]
    zeroed = hdr[:16] + b"\x00\x00\x00\x00" + hdr[20:header_size]
    calc_crc = zlib.crc32(zeroed) & 0xFFFFFFFF
    header_crc_ok = stored_crc == calc_crc

    entries_lba = struct.unpack_from("<Q", hdr, 72)[0]
    num_entries = struct.unpack_from("<I", hdr, 80)[0]
    entry_size = struct.unpack_from("<I", hdr, 84)[0]
    stored_entries_crc = struct.unpack_from("<I", hdr, 88)[0]

    if entry_size < 128 or entry_size > 1024 or num_entries == 0 or num_entries > 4096:
        return None
    total_len = num_entries * entry_size
    entries_raw = reader.read_at(entries_lba * sec, total_len)
    if len(entries_raw) < total_len:
        return None
    calc_entries_crc = zlib.crc32(entries_raw) & 0xFFFFFFFF
    if stored_entries_crc != calc_entries_crc:
        header_crc_ok = False
    return entries_lba, num_entries, entry_size, entries_raw, header_crc_ok


def _parse_gpt_entries(
    reader: ReadOnlyBlockReader,
    entries_raw: bytes,
    num_entries: int,
    entry_size: int,
    status_label: str = "Active",
) -> List[PartitionInfo]:
    sec = reader.sector_size
    parts: List[PartitionInfo] = []
    idx = 1
    for i in range(num_entries):
        entry = entries_raw[i * entry_size : (i + 1) * entry_size]
        type_guid_raw = entry[0:16]
        if type_guid_raw == b"\x00" * 16:
            continue
        part_guid = _decode_gpt_guid(entry[16:32])
        type_guid = _decode_gpt_guid(type_guid_raw)
        first_lba, last_lba = struct.unpack_from("<QQ", entry, 32)
        if last_lba < first_lba:
            continue
        name = entry[56:128].decode("utf-16le", errors="ignore").rstrip("\x00")
        size_bytes = (last_lba - first_lba + 1) * sec
        fs_probe = probe_filesystem_at(reader, first_lba * sec)
        fs_name = fs_probe.filesystem if fs_probe else "Unknown"
        label = fs_probe.label if (fs_probe and fs_probe.label) else name
        parts.append(
            PartitionInfo(
                index=idx,
                start_lba=first_lba,
                end_lba=last_lba,
                sector_size=sec,
                size_bytes=size_bytes,
                partition_type=GPT_TYPE_GUIDS.get(type_guid, type_guid),
                filesystem=fs_name,
                label=label,
                guid=part_guid,
                scheme="GPT",
                status=status_label,
            )
        )
        idx += 1
    return parts


def parse_partition_table(reader: ReadOnlyBlockReader) -> Tuple[str, List[PartitionInfo]]:
    """Parse GPT (primary & backup) or MBR/EBR partition tables from reader.

    Returns (scheme, list_of_partitions).
    Note: If primary GPT has been wiped or emptied but backup GPT at the end of the disk
    still holds the old partition entries, those entries are returned with status='Lost (Backup GPT)'.
    """
    sec = reader.sector_size
    mbr = reader.read_at(0, sec)
    if len(mbr) < 512:
        return "Unknown", []

    has_mbr_sig = mbr[510:512] == b"\x55\xaa"
    is_protective_gpt = False
    if has_mbr_sig:
        for i in range(4):
            off = 446 + i * 16
            ptype = mbr[off + 4]
            if ptype == 0xEE:
                is_protective_gpt = True
                break

    # 1. Try Primary GPT
    primary_gpt = _parse_gpt_header(reader, 1)
    if primary_gpt is not None:
        _, num_entries, entry_size, entries_raw, crc_ok = primary_gpt
        parts = _parse_gpt_entries(
            reader, entries_raw, num_entries, entry_size, status_label="Active" if crc_ok else "Damaged GPT"
        )
        # If primary GPT exists but user deleted partition entries, check backup GPT!
        if not parts and reader.size_bytes >= sec * 2:
            last_lba = (reader.size_bytes // sec) - 1
            backup_gpt = _parse_gpt_header(reader, last_lba)
            if backup_gpt is not None:
                _, b_num, b_size, b_raw, _ = backup_gpt
                b_parts = _parse_gpt_entries(
                    reader, b_raw, b_num, b_size, status_label="Lost (Backup GPT)"
                )
                if b_parts:
                    logger.info("Recovered %d deleted partition entries from backup GPT!", len(b_parts))
                    return "GPT (Backup)", b_parts
        return "GPT", parts

    # 2. Primary GPT missing — still check backup GPT at end of disk!
    if reader.size_bytes >= sec * 40:
        last_lba = (reader.size_bytes // sec) - 1
        backup_gpt = _parse_gpt_header(reader, last_lba)
        if backup_gpt is not None:
            _, b_num, b_size, b_raw, _ = backup_gpt
            b_parts = _parse_gpt_entries(
                reader, b_raw, b_num, b_size, status_label="Lost (Backup GPT)"
            )
            if b_parts:
                logger.info("Primary GPT missing; found %d entries in backup GPT!", len(b_parts))
                return "GPT (Backup)", b_parts

    if not has_mbr_sig:
        return "RAW / No Partition Table", []

    if is_protective_gpt:
        return "GPT (Empty/Corrupt)", []

    # 3. Parse MBR + Extended (EBR) partitions
    parts: List[PartitionInfo] = []
    idx = 1
    for i in range(4):
        off = 446 + i * 16
        status_byte = mbr[off]
        ptype = mbr[off + 4]
        start_lba, total_secs = struct.unpack_from("<II", mbr, off + 8)
        if ptype == 0 or total_secs == 0:
            continue
        if ptype in (0x05, 0x0F):
            ext_parts = _parse_ebr_chain(reader, start_lba, start_idx=idx)
            parts.extend(ext_parts)
            idx += len(ext_parts)
            continue
        end_lba = start_lba + total_secs - 1
        fs_probe = probe_filesystem_at(reader, start_lba * sec)
        fs_name = fs_probe.filesystem if fs_probe else MBR_TYPE_NAMES.get(ptype, f"0x{ptype:02X}")
        parts.append(
            PartitionInfo(
                index=idx,
                start_lba=start_lba,
                end_lba=end_lba,
                sector_size=sec,
                size_bytes=total_secs * sec,
                partition_type=MBR_TYPE_NAMES.get(ptype, f"Type 0x{ptype:02X}"),
                filesystem=fs_name,
                label=fs_probe.label if fs_probe else "",
                scheme="MBR",
                status="Active",
                bootable=(status_byte == 0x80),
            )
        )
        idx += 1

    return "MBR", parts


def _parse_ebr_chain(
    reader: ReadOnlyBlockReader, extended_base_lba: int, start_idx: int
) -> List[PartitionInfo]:
    sec = reader.sector_size
    parts: List[PartitionInfo] = []
    current_ebr_lba = extended_base_lba
    idx = start_idx
    visited = set()

    for _ in range(64):
        if current_ebr_lba in visited:
            break
        visited.add(current_ebr_lba)
        ebr = reader.read_at(current_ebr_lba * sec, sec)
        if len(ebr) < 512 or ebr[510:512] != b"\x55\xaa":
            break
        # Entry 0: logical partition relative to current EBR
        ptype = ebr[446 + 4]
        rel_start, total_secs = struct.unpack_from("<II", ebr, 446 + 8)
        if ptype != 0 and total_secs > 0:
            abs_start = current_ebr_lba + rel_start
            fs_probe = probe_filesystem_at(reader, abs_start * sec)
            parts.append(
                PartitionInfo(
                    index=idx,
                    start_lba=abs_start,
                    end_lba=abs_start + total_secs - 1,
                    sector_size=sec,
                    size_bytes=total_secs * sec,
                    partition_type=MBR_TYPE_NAMES.get(ptype, f"Type 0x{ptype:02X}"),
                    filesystem=fs_probe.filesystem if fs_probe else "Unknown",
                    label=fs_probe.label if fs_probe else "",
                    scheme="MBR (Logical)",
                    status="Active",
                )
            )
            idx += 1
        # Entry 1: next EBR relative to extended_base_lba
        next_type = ebr[462 + 4]
        next_rel = struct.unpack_from("<I", ebr, 462 + 8)[0]
        if next_type not in (0x05, 0x0F) or next_rel == 0:
            break
        current_ebr_lba = extended_base_lba + next_rel

    return parts
