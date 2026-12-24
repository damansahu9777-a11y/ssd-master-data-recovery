"""FAT32 parser with FAT chain walking, Long File Names (LFN), folder trees, and deleted entries."""

from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Callable, List, Optional, Set, Tuple

from ..disk_io import ReadOnlyBlockReader, is_all_zero
from ..models import DataRun, RecoverableFile, RecoverySource, categorize_extension
from .boot_sectors import BootSectorInfo

logger = logging.getLogger("ssd_recovery.fat32")

FAT32_EOC = 0x0FFFFFF8
FAT32_MAX_FAT_READ = 64 * 1024 * 1024  # Cap RAM usage at 64 MB


def _decode_dos_datetime(date_val: int, time_val: int) -> str:
    if date_val == 0:
        return ""
    year = ((date_val >> 9) & 0x7F) + 1980
    month = (date_val >> 5) & 0x0F
    day = date_val & 0x1F
    hour = (time_val >> 11) & 0x1F
    minute = (time_val >> 5) & 0x3F
    sec = (time_val & 0x1F) * 2
    if 1 <= month <= 12 and 1 <= day <= 31:
        return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{sec:02d}"
    return ""


def _extract_lfn_fragment(entry: bytes) -> str:
    raw = entry[1:11] + entry[14:26] + entry[28:32]
    text = raw.decode("utf-16le", errors="ignore")
    nul = text.find("\x00")
    return text[:nul] if nul != -1 else text


def _short_name(entry: bytes, is_deleted: bool) -> str:
    base = bytearray(entry[0:8])
    if is_deleted:
        base[0] = ord("_")
    name = bytes(base).decode("ascii", errors="ignore").rstrip(" ")
    ext = entry[8:11].decode("ascii", errors="ignore").rstrip(" ")
    return f"{name}.{ext}" if ext else name


def parse_fat32_volume(
    reader: ReadOnlyBlockReader,
    boot_info: BootSectorInfo,
    max_files: int = 200_000,
    progress_cb: Optional[Callable[[str, int], None]] = None,
    cancel_event=None,
) -> Tuple[str, List[RecoverableFile]]:
    part_start = boot_info.start_offset
    bpb = reader.read_at(part_start, 512)
    if len(bpb) < 90:
        return "", []

    bytes_per_sector = struct.unpack_from("<H", bpb, 0x0B)[0]
    sectors_per_cluster = struct.unpack_from("<B", bpb, 0x0D)[0]
    reserved_sectors = struct.unpack_from("<H", bpb, 0x0E)[0]
    num_fats = struct.unpack_from("<B", bpb, 0x10)[0]
    fat_size_32 = struct.unpack_from("<I", bpb, 0x24)[0]
    root_cluster = struct.unpack_from("<I", bpb, 0x2C)[0]
    total_sectors = struct.unpack_from("<I", bpb, 0x20)[0]

    cluster_size = bytes_per_sector * sectors_per_cluster
    fat_offset = part_start + reserved_sectors * bytes_per_sector
    fat_bytes = min(fat_size_32 * bytes_per_sector, FAT32_MAX_FAT_READ)
    data_offset = fat_offset + num_fats * fat_size_32 * bytes_per_sector
    total_clusters = max(0, (total_sectors - reserved_sectors - num_fats * fat_size_32) // max(1, sectors_per_cluster))

    fat_raw = reader.read_at(fat_offset, fat_bytes, allow_bad_sectors=True)
    num_fat_entries = len(fat_raw) // 4

    def _fat_next(cluster: int) -> int:
        if 2 <= cluster < num_fat_entries:
            return struct.unpack_from("<I", fat_raw, cluster * 4)[0] & 0x0FFFFFFF
        return FAT32_EOC

    def _cluster_to_offset(cluster: int) -> int:
        return data_offset + (cluster - 2) * cluster_size

    def _get_chain(start_cluster: int, max_clusters: int = 262_144) -> List[int]:
        chain: List[int] = []
        seen: Set[int] = set()
        curr = start_cluster
        while 2 <= curr < total_clusters + 2 and curr not in seen and len(chain) < max_clusters:
            seen.add(curr)
            chain.append(curr)
            nxt = _fat_next(curr)
            if nxt >= FAT32_EOC or nxt < 2:
                break
            curr = nxt
        return chain

    def _clusters_to_runs(clusters: List[int]) -> List[DataRun]:
        if not clusters:
            return []
        runs: List[DataRun] = []
        run_start = clusters[0]
        run_len = 1
        for c in clusters[1:]:
            if c == run_start + run_len:
                run_len += 1
            else:
                runs.append(DataRun(disk_offset=_cluster_to_offset(run_start), length_bytes=run_len * cluster_size))
                run_start = c
                run_len = 1
        runs.append(DataRun(disk_offset=_cluster_to_offset(run_start), length_bytes=run_len * cluster_size))
        return runs

    volume_label = boot_info.label
    root_prefix = volume_label if volume_label else f"FAT32_{part_start // (1024 * 1024)}MB"
    recovered: List[RecoverableFile] = []
    visited_dirs: Set[int] = set()
    dir_queue: List[Tuple[int, str, bool]] = [(root_cluster, "", False)]

    while dir_queue and len(recovered) < max_files:
        if cancel_event and cancel_event.is_set():
            break
        dir_cluster, folder_rel, dir_is_deleted = dir_queue.pop(0)
        if dir_cluster < 2 or dir_cluster in visited_dirs:
            continue
        visited_dirs.add(dir_cluster)

        clusters = _get_chain(dir_cluster, max_clusters=4096)
        if not clusters:
            clusters = [dir_cluster]

        lfn_parts: List[Tuple[int, str]] = []
        for c in clusters:
            dir_data = reader.read_at(_cluster_to_offset(c), cluster_size, allow_bad_sectors=True)
            for off in range(0, len(dir_data) - 31, 32):
                entry = dir_data[off : off + 32]
                first = entry[0]
                if first == 0x00:
                    # End of directory marker
                    break
                attr = entry[11]
                is_deleted = (first == 0xE5) or dir_is_deleted

                if attr == 0x0F:
                    # Long File Name entry
                    seq = first & 0x1F
                    if first == 0xE5:
                        seq = 0
                    lfn_parts.append((seq, _extract_lfn_fragment(entry)))
                    continue

                if attr & 0x08:
                    # Volume label
                    if not volume_label and first != 0xE5:
                        lbl = entry[0:11].decode("ascii", errors="ignore").strip()
                        if lbl:
                            volume_label = lbl
                            root_prefix = lbl
                    lfn_parts.clear()
                    continue

                # Build name from LFN or DOS 8.3
                if lfn_parts:
                    if any(s == 0 for s, _ in lfn_parts):
                        name = "".join(t for _, t in reversed(lfn_parts))
                    else:
                        name = "".join(t for _, t in sorted(lfn_parts, key=lambda x: x[0]))
                    lfn_parts.clear()
                else:
                    name = _short_name(entry, is_deleted=(first == 0xE5))

                if name in (".", "..", ""):
                    continue

                hi_c = struct.unpack_from("<H", entry, 20)[0]
                lo_c = struct.unpack_from("<H", entry, 26)[0]
                start_cluster = (hi_c << 16) | lo_c
                file_size = struct.unpack_from("<I", entry, 28)[0]
                mod_time = _decode_dos_datetime(
                    struct.unpack_from("<H", entry, 24)[0],
                    struct.unpack_from("<H", entry, 22)[0],
                )
                crt_time = _decode_dos_datetime(
                    struct.unpack_from("<H", entry, 18)[0],
                    struct.unpack_from("<H", entry, 16)[0],
                )

                if attr & 0x10:
                    # Directory
                    if start_cluster >= 2:
                        sub_path = f"{folder_rel}/{name}" if folder_rel else name
                        dir_queue.append((start_cluster, sub_path, is_deleted))
                    continue

                # Regular file
                runs: List[DataRun] = []
                notes = ""
                prob = 95 if not is_deleted else 72
                if start_cluster >= 2 and file_size > 0:
                    if not is_deleted:
                        chain = _get_chain(start_cluster)
                        runs = _clusters_to_runs(chain)
                    else:
                        # For deleted FAT32 files, chain is cleared in FAT; assume contiguous from start_cluster
                        needed_clusters = (file_size + cluster_size - 1) // cluster_size
                        next_val = _fat_next(start_cluster)
                        if next_val == 0:
                            runs = [
                                DataRun(
                                    disk_offset=_cluster_to_offset(start_cluster),
                                    length_bytes=needed_clusters * cluster_size,
                                )
                            ]
                            notes = "Deleted entry; assuming contiguous clusters."
                        else:
                            runs = [
                                DataRun(
                                    disk_offset=_cluster_to_offset(start_cluster),
                                    length_bytes=min(cluster_size, file_size),
                                )
                            ]
                            prob = 35
                            notes = "Cluster chain may be reused/overwritten."

                    # Check first block for TRIM/zero
                    if runs:
                        sample = reader.read_at(runs[0].disk_offset, min(4096, file_size), allow_bad_sectors=True)
                        if sample and is_all_zero(sample):
                            prob = 5
                            status = "TRIM-Zeroed"
                            notes = "First cluster is all zeros (0x00) — likely TRIM-erased."
                        else:
                            status = "Good" if prob >= 75 else ("Partial" if prob >= 35 else "Poor")
                    else:
                        status = "Metadata Only"
                        prob = 0
                else:
                    status = "Good (Empty)" if file_size == 0 else "Metadata Only"
                    prob = 100 if file_size == 0 else 0

                ext = Path(name).suffix.lower().lstrip(".")
                full_folder = f"{root_prefix}/{folder_rel}" if folder_rel else root_prefix
                recovered.append(
                    RecoverableFile(
                        name=name,
                        extension=ext,
                        category=categorize_extension(ext).value,
                        folder_path=full_folder,
                        size_bytes=file_size,
                        source=(RecoverySource.FAT32_DELETED.value if is_deleted else RecoverySource.FAT32_FS.value),
                        filesystem="FAT32",
                        status=status,
                        probability=prob,
                        is_deleted=is_deleted,
                        disk_offset=runs[0].disk_offset if runs else _cluster_to_offset(max(2, start_cluster)),
                        partition_offset=part_start,
                        created_time=crt_time,
                        modified_time=mod_time,
                        notes=notes,
                        data_runs=runs,
                    )
                )

                if progress_cb and len(recovered) % 500 == 0:
                    progress_cb(f"Parsing FAT32 directories ({len(recovered):,} files)...", len(recovered))

    logger.info("FAT32 parse complete: %d files", len(recovered))
    return volume_label, recovered
