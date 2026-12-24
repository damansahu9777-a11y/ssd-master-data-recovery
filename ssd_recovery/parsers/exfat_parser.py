"""exFAT parser supporting contiguous (NoFatChain), fragmented chains, folder trees, and deleted entries."""

from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Callable, List, Optional, Set, Tuple

from ..disk_io import ReadOnlyBlockReader, is_all_zero
from ..models import DataRun, RecoverableFile, RecoverySource, categorize_extension
from .boot_sectors import BootSectorInfo

logger = logging.getLogger("ssd_recovery.exfat")

EXFAT_EOC = 0xFFFFFFF8
EXFAT_MAX_FAT_READ = 64 * 1024 * 1024


def _decode_exfat_timestamp(ts: int) -> str:
    if ts == 0:
        return ""
    sec = (ts & 0x1F) * 2
    minute = (ts >> 5) & 0x3F
    hour = (ts >> 11) & 0x1F
    day = (ts >> 16) & 0x1F
    month = (ts >> 21) & 0x0F
    year = ((ts >> 25) & 0x7F) + 1980
    if 1 <= month <= 12 and 1 <= day <= 31:
        return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{sec:02d}"
    return ""


def parse_exfat_volume(
    reader: ReadOnlyBlockReader,
    boot_info: BootSectorInfo,
    max_files: int = 200_000,
    progress_cb: Optional[Callable[[str, int], None]] = None,
    cancel_event=None,
) -> Tuple[str, List[RecoverableFile]]:
    part_start = boot_info.start_offset
    vbr = reader.read_at(part_start, 512)
    if len(vbr) < 120 or vbr[3:11] != b"EXFAT   ":
        return "", []

    fat_offset_sec = struct.unpack_from("<I", vbr, 80)[0]
    fat_len_sec = struct.unpack_from("<I", vbr, 84)[0]
    heap_offset_sec = struct.unpack_from("<I", vbr, 88)[0]
    cluster_count = struct.unpack_from("<I", vbr, 92)[0]
    root_cluster = struct.unpack_from("<I", vbr, 96)[0]
    bps_shift = vbr[108]
    spc_shift = vbr[109]

    sector_size = 1 << bps_shift
    cluster_size = 1 << (bps_shift + spc_shift)
    fat_offset = part_start + fat_offset_sec * sector_size
    heap_offset = part_start + heap_offset_sec * sector_size
    fat_raw = reader.read_at(fat_offset, min(fat_len_sec * sector_size, EXFAT_MAX_FAT_READ), allow_bad_sectors=True)
    num_fat_entries = len(fat_raw) // 4

    def _cluster_to_offset(cluster: int) -> int:
        return heap_offset + (cluster - 2) * cluster_size

    def _fat_next(cluster: int) -> int:
        if 2 <= cluster < num_fat_entries:
            return struct.unpack_from("<I", fat_raw, cluster * 4)[0]
        return EXFAT_EOC

    def _get_runs(start_cluster: int, data_len: int, no_fat_chain: bool, is_deleted: bool) -> List[DataRun]:
        if start_cluster < 2 or data_len <= 0:
            return []
        needed = (data_len + cluster_size - 1) // cluster_size
        if no_fat_chain or is_deleted:
            return [DataRun(disk_offset=_cluster_to_offset(start_cluster), length_bytes=needed * cluster_size)]
        chain: List[int] = []
        seen: Set[int] = set()
        curr = start_cluster
        while 2 <= curr < cluster_count + 2 and curr not in seen and len(chain) < needed + 16:
            seen.add(curr)
            chain.append(curr)
            nxt = _fat_next(curr)
            if nxt >= EXFAT_EOC or nxt < 2:
                break
            curr = nxt
        if not chain:
            return []
        runs: List[DataRun] = []
        rstart = chain[0]
        rlen = 1
        for c in chain[1:]:
            if c == rstart + rlen:
                rlen += 1
            else:
                runs.append(DataRun(disk_offset=_cluster_to_offset(rstart), length_bytes=rlen * cluster_size))
                rstart = c
                rlen = 1
        runs.append(DataRun(disk_offset=_cluster_to_offset(rstart), length_bytes=rlen * cluster_size))
        return runs

    volume_label = boot_info.label
    root_prefix = volume_label if volume_label else f"exFAT_{part_start // (1024 * 1024)}MB"
    recovered: List[RecoverableFile] = []
    visited_dirs: Set[int] = set()
    dir_queue: List[Tuple[int, int, bool, str, bool]] = [(root_cluster, 0, False, "", False)]

    while dir_queue and len(recovered) < max_files:
        if cancel_event and cancel_event.is_set():
            break
        dir_cluster, dir_size, no_chain, folder_rel, dir_deleted = dir_queue.pop(0)
        if dir_cluster < 2 or dir_cluster in visited_dirs:
            continue
        visited_dirs.add(dir_cluster)

        if dir_size > 0 and no_chain:
            needed_c = max(1, (dir_size + cluster_size - 1) // cluster_size)
            dir_bytes = reader.read_at(_cluster_to_offset(dir_cluster), min(needed_c * cluster_size, 8 * 1024 * 1024), allow_bad_sectors=True)
        else:
            # Follow FAT chain for root or fragmented directory
            chunks: List[bytes] = []
            curr = dir_cluster
            seen_c: Set[int] = set()
            while 2 <= curr < cluster_count + 2 and curr not in seen_c and len(chunks) < 256:
                seen_c.add(curr)
                chunks.append(reader.read_at(_cluster_to_offset(curr), cluster_size, allow_bad_sectors=True))
                nxt = _fat_next(curr)
                if nxt >= EXFAT_EOC or nxt < 2:
                    break
                curr = nxt
            dir_bytes = b"".join(chunks)

        i = 0
        total_entries = len(dir_bytes) // 32
        while i < total_entries:
            entry = dir_bytes[i * 32 : (i + 1) * 32]
            etype = entry[0]
            if etype == 0x00:
                break

            if etype == 0x83:
                char_count = entry[1]
                lbl = entry[2 : 2 + char_count * 2].decode("utf-16le", errors="ignore").strip()
                if lbl:
                    volume_label = lbl
                    root_prefix = lbl
                i += 1
                continue

            # File entry: 0x85 (in-use) or 0x05 (deleted)
            if etype in (0x85, 0x05):
                is_deleted = (etype == 0x05) or dir_deleted
                secondary_count = entry[1]
                file_attrs = struct.unpack_from("<H", entry, 4)[0]
                is_dir = bool(file_attrs & 0x10)
                crt_time = _decode_exfat_timestamp(struct.unpack_from("<I", entry, 8)[0])
                mod_time = _decode_exfat_timestamp(struct.unpack_from("<I", entry, 12)[0])

                if secondary_count < 2 or i + secondary_count >= total_entries:
                    i += 1
                    continue

                stream_entry = dir_bytes[(i + 1) * 32 : (i + 2) * 32]
                if stream_entry[0] not in (0xC0, 0x40):
                    i += 1
                    continue

                sec_flags = stream_entry[1]
                no_fat_chain = bool(sec_flags & 0x02)
                name_len = stream_entry[3]
                first_cluster = struct.unpack_from("<I", stream_entry, 20)[0]
                data_len = struct.unpack_from("<Q", stream_entry, 24)[0]

                name_parts: List[str] = []
                for s in range(2, secondary_count + 1):
                    ne = dir_bytes[(i + s) * 32 : (i + s + 1) * 32]
                    if ne[0] in (0xC1, 0x41):
                        name_parts.append(ne[2:32].decode("utf-16le", errors="ignore"))
                full_name = "".join(name_parts)[:name_len].rstrip("\x00")
                i += secondary_count + 1

                if not full_name:
                    continue

                if is_dir:
                    if first_cluster >= 2:
                        sub_path = f"{folder_rel}/{full_name}" if folder_rel else full_name
                        dir_queue.append((first_cluster, int(data_len), no_fat_chain, sub_path, is_deleted))
                    continue

                runs = _get_runs(first_cluster, int(data_len), no_fat_chain, is_deleted)
                prob = 96 if not is_deleted else 78
                notes = "Contiguous (NoFatChain)" if no_fat_chain else "FAT-chained"
                if is_deleted:
                    notes = f"Deleted exFAT entry; {notes}"

                if data_len == 0:
                    status = "Good (Empty)"
                    prob = 100
                elif not runs:
                    status = "Metadata Only"
                    prob = 0
                else:
                    sample = reader.read_at(runs[0].disk_offset, min(4096, int(data_len)), allow_bad_sectors=True)
                    if sample and is_all_zero(sample):
                        prob = 5
                        status = "TRIM-Zeroed"
                        notes = "First cluster is all zeros (0x00) — likely TRIM-erased."
                    else:
                        status = "Good" if prob >= 75 else "Partial"

                ext = Path(full_name).suffix.lower().lstrip(".")
                full_folder = f"{root_prefix}/{folder_rel}" if folder_rel else root_prefix
                recovered.append(
                    RecoverableFile(
                        name=full_name,
                        extension=ext,
                        category=categorize_extension(ext).value,
                        folder_path=full_folder,
                        size_bytes=int(data_len),
                        source=(RecoverySource.EXFAT_DELETED.value if is_deleted else RecoverySource.EXFAT_FS.value),
                        filesystem="exFAT",
                        status=status,
                        probability=prob,
                        is_deleted=is_deleted,
                        disk_offset=runs[0].disk_offset if runs else _cluster_to_offset(max(2, first_cluster)),
                        partition_offset=part_start,
                        created_time=crt_time,
                        modified_time=mod_time,
                        notes=notes,
                        data_runs=runs,
                    )
                )
                if progress_cb and len(recovered) % 500 == 0:
                    progress_cb(f"Parsing exFAT directories ({len(recovered):,} files)...", len(recovered))
                continue

            i += 1

    logger.info("exFAT parse complete: %d files", len(recovered))
    return volume_label, recovered
