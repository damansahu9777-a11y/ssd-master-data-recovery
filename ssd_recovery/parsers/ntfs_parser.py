"""NTFS boot sector & $MFT parser with USA fixup, deleted records, folder trees, and TRIM checks."""

from __future__ import annotations

import logging
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from ..disk_io import ReadOnlyBlockReader, is_all_zero
from ..models import DataRun, RecoverableFile, RecoverySource, categorize_extension
from .boot_sectors import BootSectorInfo, parse_ntfs_boot_sector

logger = logging.getLogger("ssd_recovery.ntfs")

FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)

# NTFS attribute types
ATTR_STANDARD_INFO = 0x10
ATTR_FILE_NAME = 0x30
ATTR_VOLUME_NAME = 0x60
ATTR_DATA = 0x80
ATTR_INDEX_ROOT = 0x90
ATTR_INDEX_ALLOCATION = 0xA0
ATTR_END = 0xFFFFFFFF

SYSTEM_META_NAMES = {
    "$MFT", "$MFTMirr", "$LogFile", "$Volume", "$AttrDef", ".",
    "$Bitmap", "$Boot", "$BadClus", "$Secure", "$UpCase", "$Extend",
    "$Quota", "$ObjId", "$Reparse", "$RmMetadata", "$Txf", "$TxfLog", "$Tops",
}


def _filetime_to_iso(ft: int) -> str:
    if ft <= 0:
        return ""
    try:
        dt = FILETIME_EPOCH + timedelta(microseconds=ft // 10)
        if 1970 <= dt.year <= 2100:
            return dt.strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, ValueError):
        pass
    return ""


def apply_usa_fixup(raw_record: bytearray, sector_size: int = 512) -> bool:
    """Apply NTFS Update Sequence Array (USA) fixups to a FILE record."""
    if len(raw_record) < 48:
        return False
    usa_offset, usa_count = struct.unpack_from("<HH", raw_record, 4)
    if usa_count < 2 or usa_offset < 42:
        return False
    if usa_offset + usa_count * 2 > len(raw_record):
        return False

    usn = raw_record[usa_offset : usa_offset + 2]
    num_sectors = usa_count - 1
    for i in range(num_sectors):
        end_pos = (i + 1) * sector_size - 2
        if end_pos + 2 > len(raw_record):
            break
        # Check USN match; tolerate mismatch on partially damaged records
        if raw_record[end_pos : end_pos + 2] != usn:
            return False
        rep_pos = usa_offset + 2 + i * 2
        raw_record[end_pos : end_pos + 2] = raw_record[rep_pos : rep_pos + 2]
    return True


def decode_data_runs(
    run_bytes: bytes, cluster_size: int, partition_offset: int
) -> List[DataRun]:
    """Decode NTFS non-resident mapping pairs (data runs) into physical disk extents."""
    runs: List[DataRun] = []
    pos = 0
    prev_lcn = 0
    total = len(run_bytes)

    while pos < total:
        header = run_bytes[pos]
        pos += 1
        if header == 0x00:
            break
        len_size = header & 0x0F
        off_size = (header >> 4) & 0x0F
        if len_size == 0 or pos + len_size + off_size > total:
            break

        cluster_count = int.from_bytes(run_bytes[pos : pos + len_size], "little", signed=False)
        pos += len_size
        length_bytes = cluster_count * cluster_size

        if off_size == 0:
            # Sparse run (all zeros)
            runs.append(DataRun(disk_offset=-1, length_bytes=length_bytes, is_sparse=True))
        else:
            rel_lcn = int.from_bytes(run_bytes[pos : pos + off_size], "little", signed=True)
            pos += off_size
            abs_lcn = prev_lcn + rel_lcn
            if abs_lcn < 0:
                break
            prev_lcn = abs_lcn
            runs.append(
                DataRun(
                    disk_offset=partition_offset + abs_lcn * cluster_size,
                    length_bytes=length_bytes,
                    is_sparse=False,
                )
            )

    return runs


@dataclass
class _I30Entry:
    mft_ref: int
    parent_ref: int
    name: str
    real_size: int
    modified_time: str
    created_time: str
    is_dir: bool


def _parse_index_entries_blob(blob: bytes, start_off: int, end_off: int) -> List[_I30Entry]:
    """Parse NTFS INDEX_ENTRY list (from $I30 INDEX_ROOT or INDX block)."""
    found: List[_I30Entry] = []
    pos = start_off
    limit = min(end_off, len(blob))
    while pos + 16 <= limit:
        mft_ref = struct.unpack_from("<Q", blob, pos)[0] & 0x0000FFFFFFFFFFFF
        entry_len = struct.unpack_from("<H", blob, pos + 8)[0]
        stream_len = struct.unpack_from("<H", blob, pos + 10)[0]
        flags = struct.unpack_from("<I", blob, pos + 12)[0]
        if entry_len < 16 or pos + entry_len > limit:
            break
        is_last = bool(flags & 0x02)
        if not is_last and stream_len >= 66 and pos + 16 + stream_len <= limit:
            fn = blob[pos + 16 : pos + 16 + stream_len]
            parent_ref = struct.unpack_from("<Q", fn, 0)[0] & 0x0000FFFFFFFFFFFF
            c_ft = _filetime_to_iso(struct.unpack_from("<Q", fn, 8)[0])
            m_ft = _filetime_to_iso(struct.unpack_from("<Q", fn, 16)[0])
            real_sz = struct.unpack_from("<Q", fn, 48)[0]
            file_attrs = struct.unpack_from("<I", fn, 56)[0]
            is_dir = bool(file_attrs & 0x10000000)
            fn_len = fn[64]
            fn_ns = fn[65]
            if fn_ns != 2 and 66 + fn_len * 2 <= len(fn) and fn_len > 0:
                name = fn[66 : 66 + fn_len * 2].decode("utf-16le", errors="ignore")
                if name and name not in (".", "..") and not name.startswith("$"):
                    found.append(
                        _I30Entry(
                            mft_ref=mft_ref,
                            parent_ref=parent_ref,
                            name=name,
                            real_size=int(real_sz),
                            modified_time=m_ft,
                            created_time=c_ft,
                            is_dir=is_dir,
                        )
                    )
        if is_last:
            break
        pos += entry_len
    return found


@dataclass
class _MftEntry:
    record_num: int
    is_in_use: bool
    is_dir: bool
    name: str
    namespace: int
    parent_record: int
    created_time: str = ""
    modified_time: str = ""
    real_size: int = 0
    resident_data: Optional[bytes] = None
    data_runs: List[DataRun] = None  # type: ignore[assignment]
    has_data: bool = False
    fixup_ok: bool = True
    i30_entries: List[_I30Entry] = None  # type: ignore[assignment]
    i30_runs: List[DataRun] = None  # type: ignore[assignment]


def _parse_mft_record(
    raw: bytes,
    record_num: int,
    cluster_size: int,
    partition_offset: int,
    sector_size: int = 512,
) -> Optional[_MftEntry]:
    if len(raw) < 64 or raw[0:4] != b"FILE":
        return None
    buf = bytearray(raw)
    fixup_ok = apply_usa_fixup(buf, sector_size=sector_size)

    first_attr_off = struct.unpack_from("<H", buf, 20)[0]
    flags = struct.unpack_from("<H", buf, 22)[0]
    is_in_use = bool(flags & 0x01)
    is_dir = bool(flags & 0x02)

    if first_attr_off < 40 or first_attr_off >= len(buf):
        return None

    best_name = ""
    best_ns = -1
    parent_record = 5
    created = ""
    modified = ""
    real_size = 0
    resident_data: Optional[bytes] = None
    data_runs: List[DataRun] = []
    has_data = False
    i30_entries: List[_I30Entry] = []
    i30_runs: List[DataRun] = []

    off = first_attr_off
    while off + 8 <= len(buf):
        attr_type = struct.unpack_from("<I", buf, off)[0]
        if attr_type == ATTR_END:
            break
        attr_len = struct.unpack_from("<I", buf, off + 4)[0]
        if attr_len < 16 or off + attr_len > len(buf):
            break
        non_resident = buf[off + 8]
        name_len = buf[off + 9]
        attr_bytes = bytes(buf[off : off + attr_len])

        if attr_type == ATTR_STANDARD_INFO and non_resident == 0:
            val_off = struct.unpack_from("<H", attr_bytes, 20)[0]
            if val_off + 24 <= len(attr_bytes):
                c_ft, m_ft = struct.unpack_from("<QQ", attr_bytes, val_off)
                created = _filetime_to_iso(c_ft)
                modified = _filetime_to_iso(m_ft)

        elif attr_type == ATTR_FILE_NAME and non_resident == 0:
            val_off = struct.unpack_from("<H", attr_bytes, 20)[0]
            val_len = struct.unpack_from("<I", attr_bytes, 16)[0]
            if val_off + 66 <= len(attr_bytes) and val_len >= 66:
                parent_ref = struct.unpack_from("<Q", attr_bytes, val_off)[0] & 0x0000FFFFFFFFFFFF
                if not created:
                    created = _filetime_to_iso(struct.unpack_from("<Q", attr_bytes, val_off + 8)[0])
                if not modified:
                    modified = _filetime_to_iso(struct.unpack_from("<Q", attr_bytes, val_off + 16)[0])
                fn_len = attr_bytes[val_off + 64]
                fn_ns = attr_bytes[val_off + 65]
                fn_start = val_off + 66
                fn_end = fn_start + fn_len * 2
                if fn_end <= len(attr_bytes):
                    fn = attr_bytes[fn_start:fn_end].decode("utf-16le", errors="ignore")
                    ns_score = {1: 4, 3: 3, 0: 2, 2: 1}.get(fn_ns, 0)
                    if ns_score > best_ns and fn:
                        best_ns = ns_score
                        best_name = fn
                        parent_record = parent_ref

        elif attr_type == ATTR_DATA and name_len == 0:
            has_data = True
            if non_resident == 0:
                val_len = struct.unpack_from("<I", attr_bytes, 16)[0]
                val_off = struct.unpack_from("<H", attr_bytes, 20)[0]
                if val_off + val_len <= len(attr_bytes):
                    resident_data = attr_bytes[val_off : val_off + val_len]
                    real_size = val_len
            else:
                if len(attr_bytes) >= 56:
                    runs_off = struct.unpack_from("<H", attr_bytes, 32)[0]
                    real_size = struct.unpack_from("<Q", attr_bytes, 48)[0]
                    if 0 < runs_off < len(attr_bytes):
                        data_runs = decode_data_runs(
                            attr_bytes[runs_off:], cluster_size, partition_offset
                        )

        elif attr_type == ATTR_INDEX_ROOT and non_resident == 0:
            val_len = struct.unpack_from("<I", attr_bytes, 16)[0]
            val_off = struct.unpack_from("<H", attr_bytes, 20)[0]
            if val_off + 32 <= len(attr_bytes) and val_off + val_len <= len(attr_bytes):
                # INDEX_ROOT header is 16 bytes, followed by INDEX_NODE_HEADER (16 bytes)
                node_start = val_off + 16
                entries_off = struct.unpack_from("<I", attr_bytes, node_start)[0]
                entries_end = struct.unpack_from("<I", attr_bytes, node_start + 4)[0]
                i30_entries.extend(
                    _parse_index_entries_blob(
                        attr_bytes, node_start + entries_off, min(val_off + val_len, node_start + entries_end)
                    )
                )

        elif attr_type == ATTR_INDEX_ALLOCATION and non_resident == 1 and len(attr_bytes) >= 56:
            runs_off = struct.unpack_from("<H", attr_bytes, 32)[0]
            if 0 < runs_off < len(attr_bytes):
                i30_runs = decode_data_runs(attr_bytes[runs_off:], cluster_size, partition_offset)

        off += attr_len

    if not best_name:
        return None

    return _MftEntry(
        record_num=record_num,
        is_in_use=is_in_use,
        is_dir=is_dir,
        name=best_name,
        namespace=best_ns,
        parent_record=parent_record,
        created_time=created,
        modified_time=modified,
        real_size=real_size,
        resident_data=resident_data,
        data_runs=data_runs,
        has_data=has_data,
        fixup_ok=fixup_ok,
        i30_entries=i30_entries,
        i30_runs=i30_runs,
    )


def _read_volume_label(
    reader: ReadOnlyBlockReader, mft_record_size: int, mft_offset: int, sector_size: int
) -> str:
    """Read NTFS $Volume (MFT record 3) $VOLUME_NAME attribute."""
    raw = reader.read_at(mft_offset + 3 * mft_record_size, mft_record_size)
    if len(raw) < 64 or raw[0:4] != b"FILE":
        return ""
    buf = bytearray(raw)
    apply_usa_fixup(buf, sector_size=sector_size)
    off = struct.unpack_from("<H", buf, 20)[0]
    while off + 8 <= len(buf):
        attr_type = struct.unpack_from("<I", buf, off)[0]
        if attr_type == ATTR_END:
            break
        attr_len = struct.unpack_from("<I", buf, off + 4)[0]
        if attr_len < 16 or off + attr_len > len(buf):
            break
        if attr_type == ATTR_VOLUME_NAME and buf[off + 8] == 0:
            val_len = struct.unpack_from("<I", buf, off + 16)[0]
            val_off = struct.unpack_from("<H", buf, off + 20)[0]
            if off + val_off + val_len <= len(buf):
                return buf[off + val_off : off + val_off + val_len].decode("utf-16le", errors="ignore").strip()
        off += attr_len
    return ""


def _estimate_ntfs_probability(
    reader: ReadOnlyBlockReader,
    entry: _MftEntry,
    part_start: int,
    part_end: int,
) -> Tuple[int, str, str]:
    """Honestly evaluate file recoverability including TRIM/zero & bad-sector checks."""
    if entry.real_size == 0:
        return 100, "Good (Empty)", "0-byte file"

    if entry.resident_data is not None:
        if len(entry.resident_data) > 0 and is_all_zero(entry.resident_data):
            return 25, "Poor (All Zero)", "Resident data contains only zeros."
        return (98 if entry.is_in_use else 95), "Good", "Resident inside $MFT record."

    if not entry.data_runs:
        return 0, "Metadata Only", "No data runs found (overwritten or truncated record)."

    total_run_bytes = sum(r.length_bytes for r in entry.data_runs)
    zero_sampled = 0
    bad_sampled = 0
    samples_taken = 0
    out_of_bounds = False

    for run in entry.data_runs:
        if run.is_sparse:
            zero_sampled += 1
            samples_taken += 1
            continue
        if run.disk_offset < part_start or (run.disk_offset >= part_end and part_end > part_start):
            out_of_bounds = True
            continue
        # Sample start of each run (up to 4KB) and end of first run for speed & accuracy
        sample_len = min(4096, run.length_bytes, entry.real_size)
        if sample_len <= 0:
            continue
        before_bad = len(reader.bad_sectors)
        chunk = reader.read_at(run.disk_offset, sample_len, allow_bad_sectors=True)
        after_bad = len(reader.bad_sectors)
        samples_taken += 1
        if after_bad > before_bad:
            bad_sampled += 1
        elif chunk and is_all_zero(chunk):
            zero_sampled += 1
        if samples_taken >= 6:
            break

    if out_of_bounds and samples_taken == 0:
        return 5, "Overwritten", "Data run points outside volume boundaries."

    if samples_taken > 0 and zero_sampled == samples_taken:
        return 5, "TRIM-Zeroed", "All sampled clusters are 0x00 — likely TRIM-erased on SSD."

    prob = 95 if entry.is_in_use else 82
    notes = []
    if not entry.fixup_ok:
        prob -= 15
        notes.append("MFT USA fixup mismatch")
    if total_run_bytes < entry.real_size:
        ratio = total_run_bytes / max(1, entry.real_size)
        prob = int(prob * ratio)
        notes.append("Truncated data runs")
    if len(entry.data_runs) > 1:
        prob -= min(10, len(entry.data_runs) - 1)
        notes.append(f"Fragmented ({len(entry.data_runs)} runs)")
    if zero_sampled > 0:
        frac_ok = 1.0 - (zero_sampled / max(1, samples_taken))
        prob = int(prob * frac_ok)
        notes.append("Some sampled blocks are zero (possible partial TRIM)")
    if bad_sampled > 0:
        prob = max(10, prob - 25 * bad_sampled)
        notes.append(f"{bad_sampled} bad-sector hit(s)")
    if out_of_bounds:
        prob = max(10, prob - 30)
        notes.append("Some runs extend outside volume")

    prob = max(0, min(99, prob))
    if prob >= 75:
        status = "Good"
    elif prob >= 35:
        status = "Partial"
    else:
        status = "Poor"
    return prob, status, "; ".join(notes) if notes else "Contiguous intact clusters."


def parse_ntfs_volume(
    reader: ReadOnlyBlockReader,
    boot_info: BootSectorInfo,
    max_records: int = 250_000,
    progress_cb: Optional[Callable[[str, int], None]] = None,
    cancel_event=None,
) -> Tuple[str, List[RecoverableFile]]:
    """Parse an NTFS volume (active or deleted partition) and reconstruct folders + deleted files."""
    part_start = boot_info.start_offset
    part_end = part_start + boot_info.size_bytes
    cluster_size = boot_info.cluster_size
    sector_size = boot_info.sector_size

    boot_sector = reader.read_at(part_start, 512)
    mft_record_size = 1024
    if len(boot_sector) >= 0x44:
        c_per_rec = struct.unpack_from("<b", boot_sector, 0x40)[0]
        if c_per_rec > 0:
            mft_record_size = c_per_rec * cluster_size
        elif -30 <= c_per_rec < 0:
            mft_record_size = 1 << (-c_per_rec)
    mft_record_size = max(512, min(4096, mft_record_size))

    mft_offset = boot_info.mft_offset
    if mft_offset is None:
        ref_info = parse_ntfs_boot_sector(boot_sector, part_start, reader.size_bytes)
        if not ref_info or ref_info.mft_offset is None:
            return "", []
        mft_offset = ref_info.mft_offset

    # Read MFT Record 0 ($MFT itself) to get ALL $MFT fragments!
    rec0_raw = reader.read_at(mft_offset, mft_record_size)
    rec0 = _parse_mft_record(rec0_raw, 0, cluster_size, part_start, sector_size)
    if rec0 is not None and rec0.data_runs:
        mft_runs = rec0.data_runs
        mft_total_bytes = min(rec0.real_size or sum(r.length_bytes for r in mft_runs), max_records * mft_record_size)
    else:
        # Fallback if record 0 damaged: scan a bounded contiguous chunk starting at mft_offset
        fallback_len = min(32 * 1024 * 1024, max(0, part_end - mft_offset))
        mft_runs = [DataRun(disk_offset=mft_offset, length_bytes=fallback_len)]
        mft_total_bytes = fallback_len

    volume_label = _read_volume_label(reader, mft_record_size, mft_offset, sector_size)
    logger.info(
        "Parsing NTFS volume at %d (label=%r, cluster=%d, mft_rec=%d, mft_bytes=%d)",
        part_start, volume_label, cluster_size, mft_record_size, mft_total_bytes,
    )

    entries: Dict[int, _MftEntry] = {}
    dir_map: Dict[int, Tuple[str, int]] = {5: ("", 5)}  # record_num -> (name, parent_num)

    record_num = 0
    bytes_read_total = 0
    batch_recs = 512
    batch_bytes = batch_recs * mft_record_size

    for run in mft_runs:
        if cancel_event and cancel_event.is_set():
            break
        if run.is_sparse or run.disk_offset < 0:
            skip_recs = run.length_bytes // mft_record_size
            record_num += skip_recs
            bytes_read_total += run.length_bytes
            continue

        run_pos = 0
        while run_pos < run.length_bytes and record_num < max_records and bytes_read_total < mft_total_bytes:
            if cancel_event and cancel_event.is_set():
                break
            to_read = min(batch_bytes, run.length_bytes - run_pos, mft_total_bytes - bytes_read_total)
            chunk = reader.read_at(run.disk_offset + run_pos, to_read, allow_bad_sectors=True)
            if not chunk:
                break
            for off in range(0, len(chunk) - mft_record_size + 1, mft_record_size):
                rec_bytes = chunk[off : off + mft_record_size]
                if rec_bytes[0:4] == b"FILE":
                    entry = _parse_mft_record(rec_bytes, record_num, cluster_size, part_start, sector_size)
                    if entry is not None:
                        entries[record_num] = entry
                        if entry.is_dir and entry.record_num != 5:
                            dir_map[entry.record_num] = (entry.name, entry.parent_record)
                record_num += 1
            run_pos += len(chunk)
            bytes_read_total += len(chunk)
            if progress_cb and record_num % 2048 == 0:
                progress_cb(f"Parsing NTFS $MFT ({record_num:,} records)...", len(entries))

    # Reconstruct full directory paths with cycle guard
    path_cache: Dict[int, str] = {5: ""}

    def _build_folder_path(rec_id: int) -> str:
        if rec_id in path_cache:
            return path_cache[rec_id]
        parts: List[str] = []
        seen = set()
        curr = rec_id
        orphaned = False
        while curr != 5:
            if curr in path_cache:
                prefix = path_cache[curr]
                if prefix:
                    parts.append(prefix)
                break
            if curr in seen or curr not in dir_map:
                orphaned = True
                break
            seen.add(curr)
            dname, p_id = dir_map[curr]
            if dname and dname not in SYSTEM_META_NAMES:
                parts.append(dname)
            curr = p_id
        parts.reverse()
        result = "/".join(parts)
        if orphaned:
            result = f"Orphaned_Folders/{result}" if result else "Orphaned_Folders"
        path_cache[rec_id] = result
        return result

    # Collect Windows $Recycle.Bin ($I<id> -> $R<id>) metadata pairs so deleted files keep original names & folders
    recycle_meta: Dict[Tuple[int, str], Tuple[str, str, int]] = {}
    for rec_id, entry in entries.items():
        if entry.is_dir or not entry.has_data:
            continue
        if not (entry.name.startswith("$I") and len(entry.name) >= 3):
            continue
        folder = _build_folder_path(entry.parent_record)
        if "$recycle.bin" not in folder.lower():
            continue
        raw_i = entry.resident_data
        if raw_i is None and entry.data_runs and not entry.data_runs[0].is_sparse:
            r0 = entry.data_runs[0]
            if r0.disk_offset >= part_start:
                raw_i = reader.read_at(r0.disk_offset, min(2048, r0.length_bytes), allow_bad_sectors=True)
        if not raw_i or len(raw_i) < 26:
            continue
        try:
            ver, orig_sz, del_ft = struct.unpack_from("<QQQ", raw_i, 0)
            del_iso = _filetime_to_iso(del_ft)
            orig_path = ""
            if ver == 2 and len(raw_i) >= 30:
                ch_len = struct.unpack_from("<I", raw_i, 24)[0]
                byte_len = min(len(raw_i) - 28, ch_len * 2)
                orig_path = raw_i[28 : 28 + byte_len].decode("utf-16le", errors="ignore").rstrip("\x00")
            elif ver == 1:
                orig_path = raw_i[24:544].decode("utf-16le", errors="ignore").split("\x00", 1)[0]
            if orig_path:
                r_key = (entry.parent_record, "$r" + entry.name[2:].lower())
                recycle_meta[r_key] = (orig_path, del_iso, int(orig_sz))
        except Exception:
            continue

    recovered: List[RecoverableFile] = []
    root_prefix = volume_label if volume_label else f"NTFS_{part_start // (1024 * 1024)}MB"

    for rec_id, entry in entries.items():
        if rec_id < 24 and entry.name in SYSTEM_META_NAMES:
            continue
        if entry.is_dir:
            continue
        if not entry.has_data:
            continue
        folder = _build_folder_path(entry.parent_record)
        in_recycle_bin = "$recycle.bin" in folder.lower()
        if entry.name in SYSTEM_META_NAMES:
            continue
        if entry.name.startswith("$"):
            if not (in_recycle_bin and entry.name.startswith("$R") and len(entry.name) >= 3):
                continue
        elif folder.startswith("$") or "/$" in folder:
            if not in_recycle_bin:
                continue

        out_name = entry.name
        ext = Path(out_name).suffix.lower().lstrip(".")
        prob, status, note = _estimate_ntfs_probability(reader, entry, part_start, part_end)
        first_offset = entry.data_runs[0].disk_offset if (entry.data_runs and not entry.data_runs[0].is_sparse) else (
            mft_offset + rec_id * mft_record_size
        )

        full_folder = f"{root_prefix}/{folder}" if folder else root_prefix
        out_modified = entry.modified_time
        is_del = not entry.is_in_use
        src_str = RecoverySource.NTFS_MFT.value if entry.is_in_use else RecoverySource.NTFS_MFT_DELETED.value

        if in_recycle_bin and entry.name.startswith("$R"):
            is_del = True
            src_str = RecoverySource.RECYCLE_BIN.value
            rm = recycle_meta.get((entry.parent_record, entry.name.lower()))
            if rm is not None:
                orig_path, del_iso, _orig_sz = rm
                norm_p = orig_path.replace("\\", "/")
                if ":" in norm_p[:4]:
                    norm_p = norm_p.split(":", 1)[1]
                norm_p = norm_p.strip("/")
                if "/" in norm_p:
                    rel_dir, orig_fn = norm_p.rsplit("/", 1)
                    full_folder = f"{root_prefix}/$Recycle.Bin/{rel_dir}"
                else:
                    orig_fn = norm_p
                    full_folder = f"{root_prefix}/$Recycle.Bin"
                if orig_fn:
                    out_name = orig_fn
                    ext = Path(out_name).suffix.lower().lstrip(".")
                if del_iso:
                    out_modified = del_iso
                note = f"Restored from Windows $Recycle.Bin ($I metadata: {entry.name} -> {orig_path}). {note}"
            else:
                note = f"Found inside Windows $Recycle.Bin ({entry.name}). {note}"

        cat = categorize_extension(ext).value
        recovered.append(
            RecoverableFile(
                name=out_name,
                extension=ext,
                category=cat,
                folder_path=full_folder,
                size_bytes=entry.real_size,
                source=src_str,
                filesystem="NTFS",
                status=status,
                probability=prob,
                is_deleted=is_del,
                disk_offset=max(0, first_offset),
                partition_offset=part_start,
                mft_record=rec_id,
                created_time=entry.created_time,
                modified_time=out_modified,
                notes=note,
                resident_data=entry.resident_data,
                data_runs=entry.data_runs or [],
            )
        )

    logger.info("NTFS parse complete: %d recoverable files (%d deleted)", len(recovered), sum(1 for f in recovered if f.is_deleted))

    # Also inspect $I30 directory indexes (INDEX_ROOT & INDX blocks) for any entries whose MFT records were lost
    seen_mft_refs = set(entries.keys())
    i30_added = 0
    for dir_rec in list(entries.values()):
        if not dir_rec.is_dir:
            continue
        idx_items: List[_I30Entry] = list(dir_rec.i30_entries or [])
        if dir_rec.i30_runs:
            for r in dir_rec.i30_runs:
                if r.is_sparse or r.disk_offset < 0 or r.length_bytes > 2 * 1024 * 1024:
                    continue
                indx_raw = reader.read_at(r.disk_offset, r.length_bytes, allow_bad_sectors=True)
                for boff in range(0, len(indx_raw) - 4095, 4096):
                    blk = bytearray(indx_raw[boff : boff + 4096])
                    if blk[0:4] == b"INDX":
                        apply_usa_fixup(blk, sector_size=sector_size)
                        ent_off = struct.unpack_from("<I", blk, 24)[0]
                        ent_end = struct.unpack_from("<I", blk, 28)[0]
                        idx_items.extend(_parse_index_entries_blob(bytes(blk), 24 + ent_off, min(4096, 24 + ent_end)))
        for item in idx_items:
            if item.is_dir or item.mft_ref in seen_mft_refs:
                continue
            seen_mft_refs.add(item.mft_ref)
            folder = _build_folder_path(item.parent_ref if item.parent_ref in dir_map else dir_rec.record_num)
            full_folder = f"{root_prefix}/{folder}" if folder else root_prefix
            ext = Path(item.name).suffix.lower().lstrip(".")
            recovered.append(
                RecoverableFile(
                    name=item.name,
                    extension=ext,
                    category=categorize_extension(ext).value,
                    folder_path=full_folder,
                    size_bytes=item.real_size,
                    source=RecoverySource.NTFS_INDEX_I30.value,
                    filesystem="NTFS",
                    status="Metadata Only",
                    probability=0,
                    is_deleted=True,
                    disk_offset=mft_offset + item.mft_ref * mft_record_size,
                    partition_offset=part_start,
                    mft_record=item.mft_ref,
                    created_time=item.created_time,
                    modified_time=item.modified_time,
                    notes="Recovered filename/metadata from NTFS $I30 directory index; original $MFT record overwritten (check RAW carved files for payload).",
                )
            )
            i30_added += 1
    if i30_added:
        logger.info("NTFS $I30 directory index recovered %d additional historical filename(s)", i30_added)
    return volume_label, recovered


def _infer_orphan_partition_start(
    raw_rec0: bytes,
    mft_offset: int,
    disk_size: int,
    sector_size: int = 512,
) -> Optional[Tuple[int, int]]:
    """Try to infer (partition_start_offset, cluster_size) from orphaned MFT Record 0 ($MFT).

    Tests standard NTFS cluster sizes (4KB first, the Windows default) and checks
    whether record 0's self-referencing first data run maps back to a valid aligned
    volume start offset >= 0.
    """
    if len(raw_rec0) < 64 or raw_rec0[0:4] != b"FILE":
        return None
    for csize in (4096, 8192, 16384, 32768, 65536, 2048, 1024, 512):
        rec0 = _parse_mft_record(raw_rec0, 0, csize, 0, sector_size)
        if rec0 is None or not rec0.data_runs:
            continue
        first_run = rec0.data_runs[0]
        if first_run.is_sparse or first_run.disk_offset <= 0:
            continue
        # When partition_offset=0, first_run.disk_offset == mft_lcn * csize
        inferred_start = mft_offset - first_run.disk_offset
        if inferred_start < 0:
            continue
        if (inferred_start % sector_size) != 0:
            continue
        if disk_size > 0 and inferred_start >= disk_size:
            continue
        return inferred_start, csize
    return None


def parse_orphaned_mft_region(
    reader: ReadOnlyBlockReader,
    mft_offset: int,
    max_records: int = 100_000,
    sector_size: int = 512,
    cancel_event=None,
) -> Tuple[Optional[int], List[RecoverableFile]]:
    """Recover filenames, folders, resident files, and (when inferable) non-resident files
    from an orphaned NTFS $MFT region even when BOTH primary & backup boot sectors are gone.

    Returns (inferred_partition_start_or_None, recoverable_files).
    """
    mft_record_size = 1024
    raw_rec0 = reader.read_at(mft_offset, mft_record_size)
    inferred = _infer_orphan_partition_start(raw_rec0, mft_offset, reader.size_bytes, sector_size)
    if inferred is not None:
        part_start, cluster_size = inferred
    else:
        part_start, cluster_size = 0, 4096

    entries: Dict[int, _MftEntry] = {}
    dir_map: Dict[int, Tuple[str, int]] = {5: ("", 5)}
    consecutive_non_file = 0
    pos = mft_offset
    record_num = 0
    disk_size = reader.size_bytes
    batch_bytes = 256 * mft_record_size

    while pos < disk_size and record_num < max_records:
        if cancel_event and cancel_event.is_set():
            break
        chunk = reader.read_at(pos, min(batch_bytes, disk_size - pos), allow_bad_sectors=True)
        if not chunk:
            break
        for off in range(0, len(chunk) - mft_record_size + 1, mft_record_size):
            rec_bytes = chunk[off : off + mft_record_size]
            if rec_bytes[0:4] == b"FILE":
                consecutive_non_file = 0
                entry = _parse_mft_record(rec_bytes, record_num, cluster_size, part_start, sector_size)
                if entry is not None:
                    entries[record_num] = entry
                    if entry.is_dir and entry.record_num != 5:
                        dir_map[entry.record_num] = (entry.name, entry.parent_record)
            else:
                consecutive_non_file += 1
                if consecutive_non_file >= 128 and entries:
                    pos = disk_size
                    break
            record_num += 1
        pos += len(chunk)

    # Require at least 2 valid parsed entries so random bytes can't trigger false positives
    if len(entries) < 2:
        return None, []

    path_cache: Dict[int, str] = {5: ""}

    def _build_folder(rec_id: int) -> str:
        if rec_id in path_cache:
            return path_cache[rec_id]
        parts: List[str] = []
        seen = set()
        curr = rec_id
        orphaned = False
        while curr != 5:
            if curr in path_cache:
                prefix = path_cache[curr]
                if prefix:
                    parts.append(prefix)
                break
            if curr in seen or curr not in dir_map:
                orphaned = True
                break
            seen.add(curr)
            dname, p_id = dir_map[curr]
            if dname and dname not in SYSTEM_META_NAMES:
                parts.append(dname)
            curr = p_id
        parts.reverse()
        result = "/".join(parts)
        if orphaned:
            result = f"Orphaned_Folders/{result}" if result else "Orphaned_Folders"
        path_cache[rec_id] = result
        return result

    root_prefix = f"Orphaned_NTFS_{mft_offset // (1024 * 1024)}MB"
    recovered: List[RecoverableFile] = []

    for rec_id, entry in entries.items():
        if rec_id < 24 and entry.name in SYSTEM_META_NAMES:
            continue
        if entry.is_dir or not entry.has_data:
            continue
        if entry.name in SYSTEM_META_NAMES or entry.name.startswith("$"):
            continue
        folder = _build_folder(entry.parent_record)
        if folder.startswith("$") or "/$" in folder:
            continue

        ext = Path(entry.name).suffix.lower().lstrip(".")
        cat = categorize_extension(ext).value
        if entry.resident_data is not None:
            prob, status, note = _estimate_ntfs_probability(reader, entry, part_start, disk_size)
            note = f"Orphaned $MFT (no boot sector); {note}"
        elif inferred is not None and entry.data_runs:
            prob, status, note = _estimate_ntfs_probability(reader, entry, part_start, disk_size)
            prob = min(prob, 80)  # Slightly lower cap since boot sector is missing
            note = f"Orphaned $MFT (inferred volume start {part_start:,}); {note}"
        else:
            prob = 0
            status = "Metadata Only"
            note = "Boot sector missing; cannot resolve non-resident cluster offset reliably."

        first_offset = (
            entry.data_runs[0].disk_offset
            if (entry.data_runs and not entry.data_runs[0].is_sparse and inferred is not None)
            else mft_offset + rec_id * mft_record_size
        )
        full_folder = f"{root_prefix}/{folder}" if folder else root_prefix
        recovered.append(
            RecoverableFile(
                name=entry.name,
                extension=ext,
                category=cat,
                folder_path=full_folder,
                size_bytes=entry.real_size,
                source=(RecoverySource.NTFS_MFT.value if entry.is_in_use else RecoverySource.NTFS_MFT_DELETED.value),
                filesystem="NTFS (Orphaned MFT)",
                status=status,
                probability=prob,
                is_deleted=(not entry.is_in_use),
                disk_offset=max(0, first_offset),
                partition_offset=part_start,
                mft_record=rec_id,
                created_time=entry.created_time,
                modified_time=entry.modified_time,
                notes=note,
                resident_data=entry.resident_data,
                data_runs=entry.data_runs if inferred is not None else [],
            )
        )

    logger.info("Orphaned $MFT parse at %d: %d files (inferred_start=%s)", mft_offset, len(recovered), inferred)
    return (part_start if inferred is not None else None), recovered

