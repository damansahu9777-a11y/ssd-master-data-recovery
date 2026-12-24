"""Main recovery scan orchestrator: Quick Scan, Lost Partition Scan, and Deep Scan."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, List, Optional, Set, Tuple

from ..carving import FileCarver
from ..carving.native_accel import get_native_scanner
from ..database import RecoveryDatabase
from ..disk_io import ReadOnlyBlockReader, check_trim_status, open_disk_readonly
from ..models import DiskInfo, LostPartition, RecoverableFile, ScanMode, ScanProgress
from ..os_filter import classify_records_os_flags
from ..parsers import (
    BootSectorInfo,
    parse_exfat_boot_sector,
    parse_exfat_volume,
    parse_fat32_boot_sector,
    parse_fat32_volume,
    parse_ntfs_boot_sector,
    parse_ntfs_volume,
    parse_orphaned_mft_region,
    parse_partition_table,
    probe_filesystem_at,
)

logger = logging.getLogger("ssd_recovery.scanner")


class RecoveryScanner:
    """Executes non-destructive read-only scans and persists all findings in SQLite."""

    def __init__(self, db: RecoveryDatabase, chunk_size: int = 4 * 1024 * 1024):
        self.db = db
        self.chunk_size = chunk_size
        self.native = get_native_scanner()
        self.carver = FileCarver(chunk_size=chunk_size)

    def scan(
        self,
        disk: DiskInfo,
        mode: ScanMode,
        progress_cb: Optional[Callable[[ScanProgress], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        reader_override: Optional[ReadOnlyBlockReader] = None,
    ) -> int:
        """Run a recovery scan and return the created SQLite session_id."""
        owns_reader = reader_override is None
        reader = reader_override if reader_override is not None else open_disk_readonly(disk)
        disk_size = reader.size_bytes or disk.size_bytes
        session_id = self.db.create_session(
            device_id=disk.device_id,
            device_model=disk.model,
            disk_size_bytes=disk_size,
            sector_size=reader.sector_size,
            scan_mode=mode.value,
        )

        notes: List[str] = []
        found_partitions: List[LostPartition] = []
        seen_part_starts: Set[int] = set()
        total_files = 0
        total_scanned = 0
        zero_ratio = 0.0
        t0 = time.monotonic()

        def _emit(phase: str, done_bytes: int, total_b: int, msg: str, zero_mb: float = 0.0) -> None:
            if not progress_cb:
                return
            elapsed = max(0.001, time.monotonic() - t0)
            speed = (done_bytes / (1024 * 1024)) / elapsed if done_bytes > 0 else 0.0
            pct = min(100.0, (done_bytes / max(1, total_b)) * 100.0)
            eta = ((total_b - done_bytes) / (speed * 1024 * 1024)) if speed > 0.1 and done_bytes < total_b else None
            progress_cb(
                ScanProgress(
                    phase=phase,
                    bytes_scanned=done_bytes,
                    total_bytes=total_b,
                    percent=pct,
                    speed_mb_s=speed,
                    eta_seconds=eta,
                    found_partitions=len(found_partitions),
                    found_files=total_files,
                    bad_sectors=len(reader.bad_sectors),
                    zeroed_mb=zero_mb,
                    message=msg,
                )
            )

        try:
            # ── Phase 1: Partition table analysis (MBR / GPT / Backup GPT) ──
            _emit("Analyzing Partition Table", 0, max(1, disk_size), "Reading MBR / GPT & Backup GPT...")
            scheme, table_parts = parse_partition_table(reader)
            disk.partition_scheme = scheme
            disk.partitions = table_parts
            notes.append(f"Partition scheme detected: {scheme} ({len(table_parts)} table entries).")

            for tp in table_parts:
                bs = probe_filesystem_at(reader, tp.start_offset)
                if bs is not None:
                    is_lost_backup = "Backup GPT" in tp.status
                    lp = LostPartition(
                        start_offset=bs.start_offset,
                        size_bytes=bs.size_bytes or tp.size_bytes,
                        sector_size=bs.sector_size,
                        filesystem=bs.filesystem,
                        label=bs.label or tp.label,
                        confidence=bs.confidence,
                        evidence="Backup GPT Entry" if is_lost_backup else "Partition Table Entry",
                        cluster_size=bs.cluster_size,
                        mft_offset=bs.mft_offset,
                        already_in_table=(not is_lost_backup),
                    )
                    if lp.start_offset not in seen_part_starts:
                        seen_part_starts.add(lp.start_offset)
                        self.db.add_lost_partition(session_id, lp)
                        found_partitions.append(lp)

            # ── Phase 1b: Read-only SSD TRIM status note ──
            trim_report = check_trim_status(disk)
            notes.append(f"TRIM Status: {trim_report.summary}")

            # ── Phase 2: Lost Partition Search (LOST_PARTITION, DEEP, FULL_DISK) ──
            if mode in (ScanMode.LOST_PARTITION, ScanMode.DEEP, ScanMode.FULL_DISK) and not (cancel_event and cancel_event.is_set()):
                new_lost, z_ratio = self._scan_for_lost_partitions(
                    reader,
                    seen_part_starts,
                    lambda b, tot, zmb, msg: _emit("Searching Lost Partitions", b, tot, msg, zmb),
                    cancel_event,
                )
                zero_ratio = z_ratio
                for lp in new_lost:
                    seen_part_starts.add(lp.start_offset)
                    self.db.add_lost_partition(session_id, lp)
                    found_partitions.append(lp)
                if new_lost:
                    notes.append(f"Detected {len(new_lost)} deleted/lost partition structure(s).")
                if zero_ratio > 0.70:
                    notes.append(
                        f"WARNING: {zero_ratio * 100:.1f}% of scanned blocks are all zeros (0x00). "
                        "This strongly indicates SSD TRIM/DEALLOCATE or wiped space."
                    )
                total_scanned = max(total_scanned, disk_size)

            # Detect overlapping partitions (common when a new D: volume was created over old deleted SSD partitions)
            active_parts = [p for p in found_partitions if p.already_in_table]
            lost_parts = [p for p in found_partitions if not p.already_in_table]
            for ap in active_parts:
                for lp in lost_parts:
                    if lp.start_offset < ap.end_offset and lp.end_offset > ap.start_offset:
                        notes.append(
                            f"OVERLAP WARNING: Old {lp.filesystem} partition at {lp.start_offset // (1024*1024)} MB "
                            f"overlaps current table partition at {ap.start_offset // (1024*1024)} MB "
                            "(common after formatting/repartitioning/Windows reinstall). Overwritten sectors may be unrecoverable."
                        )

            os_files_flagged = 0

            # ── Phase 3: Filesystem Reconstruction (NTFS / FAT32 / exFAT) ──
            for lp in found_partitions:
                if cancel_event and cancel_event.is_set():
                    break
                bs = BootSectorInfo(
                    filesystem=lp.filesystem,
                    start_offset=lp.start_offset,
                    size_bytes=lp.size_bytes,
                    sector_size=lp.sector_size,
                    cluster_size=lp.cluster_size,
                    mft_offset=lp.mft_offset,
                    label=lp.label,
                    confidence=lp.confidence,
                    evidence=lp.evidence,
                )
                _emit(
                    f"Parsing {lp.filesystem} Filesystem",
                    total_scanned,
                    max(1, disk_size),
                    f"Reconstructing {lp.filesystem} folders & deleted records at {lp.start_offset // (1024 * 1024)} MB...",
                )
                files: List[RecoverableFile] = []
                if lp.filesystem == "NTFS":
                    _, files = parse_ntfs_volume(
                        reader, bs,
                        progress_cb=lambda m, cnt: _emit("Parsing NTFS $MFT", total_scanned, max(1, disk_size), m),
                        cancel_event=cancel_event,
                    )
                elif lp.filesystem == "FAT32":
                    _, files = parse_fat32_volume(
                        reader, bs,
                        progress_cb=lambda m, cnt: _emit("Parsing FAT32", total_scanned, max(1, disk_size), m),
                        cancel_event=cancel_event,
                    )
                elif lp.filesystem == "exFAT":
                    _, files = parse_exfat_volume(
                        reader, bs,
                        progress_cb=lambda m, cnt: _emit("Parsing exFAT", total_scanned, max(1, disk_size), m),
                        cancel_event=cancel_event,
                    )

                if files:
                    os_files_flagged += classify_records_os_flags(files)
                    total_files += self.db.add_files_batch(session_id, files)
                    logger.info("Stored %d %s files from partition at %d", len(files), lp.filesystem, lp.start_offset)

            # ── Phase 3b: Orphaned NTFS $MFT anchor fallback (when BOTH boot sectors are gone) ──
            if mode in (ScanMode.LOST_PARTITION, ScanMode.DEEP, ScanMode.FULL_DISK) and not (cancel_event and cancel_event.is_set()):
                known_mft_offsets = {lp.mft_offset for lp in found_partitions if lp.mft_offset is not None}
                orphan_anchors = self._scan_for_orphaned_mft_anchors(reader, known_mft_offsets, cancel_event)
                for mft_off in orphan_anchors:
                    if cancel_event and cancel_event.is_set():
                        break
                    _emit(
                        "Parsing Orphaned NTFS $MFT",
                        total_scanned,
                        max(1, disk_size),
                        f"Recovering orphaned $MFT at {mft_off // (1024 * 1024)} MB (no boot sector)...",
                    )
                    inferred_start, orphan_files = parse_orphaned_mft_region(
                        reader, mft_off, sector_size=reader.sector_size, cancel_event=cancel_event
                    )
                    if orphan_files:
                        os_files_flagged += classify_records_os_flags(orphan_files)
                        total_files += self.db.add_files_batch(session_id, orphan_files)
                        notes.append(
                            f"Recovered {len(orphan_files)} file(s) from orphaned NTFS $MFT at offset {mft_off:,}"
                            + (f" (inferred partition start {inferred_start:,})." if inferred_start is not None else ".")
                        )
                        lp = LostPartition(
                            start_offset=(inferred_start if inferred_start is not None else mft_off),
                            size_bytes=max(0, disk_size - (inferred_start if inferred_start is not None else mft_off)),
                            sector_size=reader.sector_size,
                            filesystem="NTFS (Orphaned MFT)",
                            label="No Boot Sector",
                            confidence=65 if inferred_start is not None else 45,
                            evidence="Orphaned $MFT FILE Record Cluster",
                            cluster_size=4096,
                            mft_offset=mft_off,
                            already_in_table=False,
                        )
                        self.db.add_lost_partition(session_id, lp)
                        found_partitions.append(lp)

            # ── Phase 4: Deep / Full-Disk RAW File Signature Carving ──
            if mode in (ScanMode.DEEP, ScanMode.FULL_DISK) and not (cancel_event and cancel_event.is_set()):
                known_offsets = self.db.get_known_offsets(session_id)
                carved_count_box = [0]

                def _batch_insert(batch: List[RecoverableFile]) -> None:
                    nonlocal total_files, os_files_flagged
                    os_files_flagged += classify_records_os_flags(batch)
                    n = self.db.add_files_batch(session_id, batch)
                    total_files += n
                    carved_count_box[0] += n

                _, carve_zero_ratio = self.carver.carve(
                    reader,
                    start_offset=0,
                    end_offset=disk_size,
                    skip_offsets=known_offsets,
                    progress_cb=lambda done, tot, spd, fcnt, zmb, msg: _emit(
                        "Full Disk RAW Carving" if mode == ScanMode.FULL_DISK else "Deep RAW File Carving",
                        done, tot, msg, zmb,
                    ),
                    batch_cb=_batch_insert,
                    cancel_event=cancel_event,
                )
                zero_ratio = max(zero_ratio, carve_zero_ratio)
                notes.append(f"RAW carving recovered {carved_count_box[0]} additional file(s).")
                total_scanned = disk_size

            if os_files_flagged > 0:
                notes.append(
                    f"OS Filter: Flagged {os_files_flagged:,} Windows OS/system file(s) so you can focus on personal data."
                )

            # Persist any bad sectors recorded during scan
            bad = reader.get_bad_sector_tuples()
            if bad:
                self.db.add_bad_sectors(session_id, bad)
                notes.append(f"Encountered {len(bad)} unreadable/bad sector range(s).")

            if cancel_event and cancel_event.is_set():
                notes.append("Scan was cancelled by user before completion.")

            if total_scanned == 0:
                total_scanned = min(disk_size, 1024 * 1024)

            self.db.finalize_session(
                session_id=session_id,
                total_bytes_scanned=total_scanned,
                bad_sectors_count=len(bad),
                zeroed_ratio=zero_ratio,
                notes=notes,
            )
            _emit("Completed", disk_size, max(1, disk_size), f"Scan complete — {total_files:,} files found.")
            return session_id
        finally:
            if owns_reader:
                reader.close()

    def _scan_for_lost_partitions(
        self,
        reader: ReadOnlyBlockReader,
        existing_starts: Set[int],
        progress_cb: Optional[Callable[[int, int, float, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[List[LostPartition], float]:
        """Scan every sector for lost NTFS/FAT32/exFAT primary & backup boot sectors."""
        total = reader.size_bytes
        found: List[LostPartition] = []
        seen = set(existing_starts)

        # Signatures searched at fast chunk speed (using C++ native library when loaded!)
        boot_markers = [
            (1, b"NTFS    "),
            (2, b"EXFAT   "),
            (3, b"FAT32   "),
        ]
        pos = 0
        zero_blocks = 0
        total_blocks = 0

        while pos < total:
            if cancel_event and cancel_event.is_set():
                break
            to_read = min(self.chunk_size, total - pos)
            chunk = reader.read_at(pos, to_read, allow_bad_sectors=True)
            if not chunk:
                break

            n_blk = (len(chunk) + 4095) // 4096
            total_blocks += n_blk
            z_blk = self.native.count_zero_blocks(chunk, 4096)
            zero_blocks += z_blk

            if z_blk < n_blk:
                # Search for markers anywhere in chunk, verify exact sector offset
                for marker_id, marker in boot_markers:
                    search_from = 0
                    while True:
                        idx = chunk.find(marker, search_from)
                        if idx == -1:
                            break
                        search_from = idx + 1
                        if marker_id in (1, 2):  # NTFS / EXFAT sit at sector + 3
                            sec_rel = idx - 3
                        else:  # FAT32 sits at sector + 0x52
                            sec_rel = idx - 0x52
                        if sec_rel < 0 or (sec_rel % 512) != 0 or sec_rel + 512 > len(chunk):
                            continue
                        sec_bytes = chunk[sec_rel : sec_rel + 512]
                        abs_sec_off = pos + sec_rel

                        if marker_id == 1:
                            bs = parse_ntfs_boot_sector(sec_bytes, abs_sec_off, total, is_backup=False)
                            if bs is not None and bs.mft_offset is not None:
                                mft_sig = reader.read_at(bs.mft_offset, 4)
                                if mft_sig != b"FILE":
                                    # Likely the NTFS backup boot sector at end of volume!
                                    bs = None
                            if bs is None:
                                # Try interpreting it as an NTFS backup boot sector at end of volume!
                                bs_bkp = parse_ntfs_boot_sector(sec_bytes, abs_sec_off, total, is_backup=True)
                                if bs_bkp is not None and bs_bkp.mft_offset is not None:
                                    if reader.read_at(bs_bkp.mft_offset, 4) == b"FILE":
                                        bs = bs_bkp
                        elif marker_id == 2:
                            bs = parse_exfat_boot_sector(sec_bytes, abs_sec_off, total, is_backup=False)
                            if bs is None:
                                bs = parse_exfat_boot_sector(sec_bytes, abs_sec_off, total, is_backup=True)
                        else:
                            bs = parse_fat32_boot_sector(sec_bytes, abs_sec_off, total, is_backup=False)
                            if bs is None:
                                bs = parse_fat32_boot_sector(sec_bytes, abs_sec_off, total, is_backup=True)

                        if bs is None:
                            continue
                        if bs.start_offset in seen:
                            continue
                        seen.add(bs.start_offset)
                        found.append(
                            LostPartition(
                                start_offset=bs.start_offset,
                                size_bytes=bs.size_bytes,
                                sector_size=bs.sector_size,
                                filesystem=bs.filesystem,
                                label=bs.label,
                                confidence=bs.confidence,
                                evidence=bs.evidence,
                                cluster_size=bs.cluster_size,
                                mft_offset=bs.mft_offset,
                                already_in_table=False,
                            )
                        )
                        logger.info(
                            "Found LOST %s partition at offset %d (size=%d, evidence=%s)",
                            bs.filesystem, bs.start_offset, bs.size_bytes, bs.evidence,
                        )

            pos += len(chunk)
            if progress_cb:
                zmb = (zero_blocks * 4096) / (1024 * 1024)
                progress_cb(pos, total, zmb, f"Scanning for lost NTFS/FAT32/exFAT partitions ({len(found)} found)...")

        zero_ratio = zero_blocks / max(1, total_blocks)
        return found, zero_ratio

    def _scan_for_orphaned_mft_anchors(
        self,
        reader: ReadOnlyBlockReader,
        known_mft_offsets: Set[int],
        cancel_event: Optional[threading.Event] = None,
    ) -> List[int]:
        """Locate clusters of consecutive 1024-byte NTFS 'FILE' records not covered by known boot sectors."""
        total = reader.size_bytes
        anchors: List[int] = []
        pos = 0
        # Track skip window so we don't emit hundreds of anchors inside the same $MFT
        skip_until = 0
        known_sorted = sorted(known_mft_offsets)

        while pos < total:
            if cancel_event and cancel_event.is_set():
                break
            to_read = min(self.chunk_size, total - pos)
            chunk = reader.read_at(pos, to_read, allow_bad_sectors=True)
            if not chunk:
                break

            n_blk = (len(chunk) + 4095) // 4096
            if self.native.count_zero_blocks(chunk, 4096) < n_blk:
                hits = self.native.scan_signatures(chunk, [(1, b"FILE")], stride=512, max_hits=16384)
                for rel, _sid in hits:
                    abs_off = pos + rel
                    if abs_off < skip_until:
                        continue
                    # Skip if inside a 64 MB window around an already-parsed NTFS $MFT
                    if any(km <= abs_off < km + 64 * 1024 * 1024 for km in known_sorted):
                        continue
                    # Require at least one valid USA-fixup pair: FILE at +0 and FILE within next 4 records (+1024..+5120)
                    has_neighbor = False
                    for step in (1024, 2048, 3072, 4096, 5120):
                        if rel + step + 4 <= len(chunk) and chunk[rel + step : rel + step + 4] == b"FILE":
                            has_neighbor = True
                            break
                    if not has_neighbor:
                        continue
                    # Confirm valid first-attribute offset (40..1000) in record header
                    if rel + 24 <= len(chunk):
                        first_attr = int.from_bytes(chunk[rel + 20 : rel + 22], "little")
                        if not (40 <= first_attr <= 960):
                            continue
                    anchors.append(abs_off)
                    # Jump ahead 1 MB to avoid re-anchoring inside the same orphaned MFT
                    skip_until = abs_off + 1024 * 1024
                    logger.info("Detected potential orphaned NTFS $MFT anchor at offset %d", abs_off)

            pos += len(chunk)

        return anchors

