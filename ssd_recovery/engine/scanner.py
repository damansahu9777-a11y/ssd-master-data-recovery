"""Main recovery scan orchestrator: Quick, Lost Partition, Deep, Full Disk + Pause/Resume/Checkpoints."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple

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
    """Executes non-destructive read-only scans with checkpoints, pause/resume, and SQLite persistence."""

    def __init__(self, db: RecoveryDatabase, chunk_size: int = 4 * 1024 * 1024):
        self.db = db
        self.chunk_size = max(512 * 1024, chunk_size)
        self.native = get_native_scanner()
        self.carver = FileCarver(chunk_size=self.chunk_size)

    def scan(
        self,
        disk: DiskInfo,
        mode: ScanMode,
        progress_cb: Optional[Callable[[ScanProgress], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
        reader_override: Optional[ReadOnlyBlockReader] = None,
        target_partition: Optional[LostPartition] = None,
        resume_session_id: Optional[int] = None,
        session_started_cb: Optional[Callable[[int], None]] = None,
    ) -> int:
        """Run or resume a recovery scan and return the SQLite session_id."""
        owns_reader = reader_override is None
        reader = reader_override if reader_override is not None else open_disk_readonly(disk)
        disk_size = reader.size_bytes or disk.size_bytes

        # Determine scan bounds (whole disk vs single selected partition)
        scan_start = 0
        scan_end = disk_size
        selected_part_label = "Entire Disk"
        target_part_off: Optional[int] = None
        if target_partition is not None:
            scan_start = max(0, target_partition.start_offset)
            scan_end = min(disk_size, target_partition.end_offset)
            if scan_end <= scan_start:
                scan_end = disk_size
            target_part_off = target_partition.start_offset
            selected_part_label = (
                f"{target_partition.filesystem} ({target_partition.label or 'No Label'}) "
                f"@ LBA {target_partition.start_lba:,}"
            )

        total_span = max(1, scan_end - scan_start)
        resume_offset = scan_start
        is_resuming = False

        if resume_session_id is not None:
            prev = self.db.get_session_summary(resume_session_id)
            session_id = resume_session_id
            resume_offset = max(scan_start, min(scan_end, prev.last_scanned_offset))
            is_resuming = resume_offset > scan_start
            notes: List[str] = list(prev.notes)
            found_partitions: List[LostPartition] = self.db.get_lost_partitions(session_id)
            seen_part_starts: Set[int] = {p.start_offset for p in found_partitions}
            total_files = prev.total_files_found
            recoverable_files = prev.recoverable_files_count
            seen_folders: Set[str] = {fp for fp, _ in self.db.get_folder_paths(session_id) if fp}
            zero_ratio = prev.zeroed_ratio
            notes.append(f"Resumed scan from byte offset {resume_offset:,}.")
        else:
            session_id = self.db.create_session(
                device_id=disk.device_id,
                device_model=disk.model,
                disk_size_bytes=disk_size,
                sector_size=reader.sector_size,
                scan_mode=mode.value,
                block_size=self.chunk_size,
                target_partition_offset=target_part_off,
            )
            notes = []
            found_partitions = []
            seen_part_starts = set()
            total_files = 0
            recoverable_files = 0
            seen_folders = set()
            zero_ratio = 0.0

        if session_started_cb:
            session_started_cb(session_id)

        total_scanned = max(0, resume_offset - scan_start)
        last_offset = resume_offset
        t0 = time.monotonic()
        paused_accum = 0.0

        mode_names = {
            ScanMode.UNIFIED: "Unified Auto Scan (Quick → Deep)",
            ScanMode.QUICK: "Quick Scan",
            ScanMode.LOST_PARTITION: "Lost Partition Scan",
            ScanMode.DEEP: "Deep Scan",
            ScanMode.FULL_DISK: "Full Disk Scan",
        }
        scan_type_str = mode_names.get(mode, mode.value)

        def _check_pause(cur_off: int, cur_scanned: int, cur_msg: str) -> bool:
            """If pause_event is set, persist checkpoint and wait until resumed or stopped.
            Returns True if cancelled while paused.
            """
            nonlocal paused_accum
            if pause_event and pause_event.is_set():
                p_start = time.monotonic()
                pct_now = min(100.0, (cur_scanned / max(1, total_span)) * 100.0)
                self.db.save_scan_checkpoint(
                    session_id=session_id,
                    scan_status="Paused",
                    last_scanned_offset=cur_off,
                    total_bytes_scanned=cur_scanned,
                    progress_percent=pct_now,
                    bad_sectors_count=len(reader.bad_sectors),
                    zeroed_ratio=zero_ratio,
                    found_folders_count=len(seen_folders),
                    recoverable_files_count=recoverable_files,
                    notes=notes,
                )
                _emit("Paused", cur_scanned, total_span, f"Scan paused at {cur_off:,} — {cur_msg}", is_paused=True)
                while pause_event.is_set() and not (cancel_event and cancel_event.is_set()):
                    time.sleep(0.1)
                paused_accum += time.monotonic() - p_start
            return bool(cancel_event and cancel_event.is_set())

        def _emit(
            phase: str,
            done_bytes: int,
            total_b: int,
            msg: str,
            zero_mb: float = 0.0,
            is_paused: bool = False,
        ) -> None:
            if not progress_cb:
                return
            elapsed = max(0.001, time.monotonic() - t0 - paused_accum)
            done_delta = max(0, done_bytes - (resume_offset - scan_start))
            speed = (done_delta / (1024 * 1024)) / elapsed if done_delta > 0 else 0.0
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
                    scan_type=scan_type_str,
                    selected_disk=f"{disk.model} ({disk.device_id})",
                    selected_partition=selected_part_label,
                    found_folders=len(seen_folders),
                    recoverable_files=recoverable_files,
                    scanned_sectors=done_bytes // max(1, reader.sector_size),
                    elapsed_seconds=elapsed,
                    is_paused=is_paused,
                )
            )

        def _record_files(files_batch: List[RecoverableFile], part_obj: Optional[LostPartition] = None) -> int:
            nonlocal total_files, recoverable_files
            if not files_batch:
                return 0
            classify_records_os_flags(files_batch)
            n = self.db.add_files_batch(session_id, files_batch)
            total_files += n
            rec_cnt = sum(1 for f in files_batch if f.probability >= 35)
            recoverable_files += rec_cnt
            for f in files_batch:
                if f.folder_path:
                    seen_folders.add(f.folder_path)
            if part_obj is not None and part_obj.id is not None:
                # Compute real latest activity timestamp if any survived in metadata
                times = [f.modified_time for f in files_batch if f.modified_time]
                latest_ts = max(times) if times else ""
                if part_obj.already_in_table:
                    hist = f"Active partition; latest file timestamp: {latest_ts}" if latest_ts else "Active partition"
                elif latest_ts:
                    hist = f"Deleted/Lost; latest surviving file timestamp: {latest_ts}"
                else:
                    hist = "Unknown"
                part_obj.detected_files_count += n
                part_obj.recoverable_files_count += rec_cnt
                part_obj.estimated_history = hist
                self.db.update_lost_partition_stats(
                    part_obj.id,
                    part_obj.detected_files_count,
                    part_obj.recoverable_files_count,
                    estimated_history=hist,
                )
            return n

        try:
            if not is_resuming:
                # ── Phase 1: Partition table analysis (MBR / GPT / Backup GPT) ──
                _emit("Analyzing Partition Table", 0, total_span, "Reading MBR / GPT & Backup GPT...")
                scheme, table_parts = parse_partition_table(reader)
                disk.partition_scheme = scheme
                disk.partitions = table_parts
                notes.append(f"Partition scheme detected: {scheme} ({len(table_parts)} table entries).")

                if target_partition is not None:
                    # Ensure target partition is recorded in this session
                    if target_partition.start_offset not in seen_part_starts:
                        seen_part_starts.add(target_partition.start_offset)
                        tp_copy = LostPartition(**{**target_partition.__dict__, "id": None})
                        self.db.add_lost_partition(session_id, tp_copy)
                        found_partitions.append(tp_copy)
                else:
                    active_mount = disk.mount_points[0].rstrip("\\/") if len(disk.mount_points) == 1 else "Unknown"
                    for tp in table_parts:
                        bs = probe_filesystem_at(reader, tp.start_offset)
                        if bs is not None:
                            is_lost_backup = "Backup GPT" in tp.status
                            drv = tp.mount_point or (active_mount if not is_lost_backup and active_mount else "Unknown")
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
                                previous_drive_letter=drv or "Unknown",
                                estimated_history=("Active partition" if not is_lost_backup else "Unknown"),
                                partition_status=("Deleted (Backup GPT)" if is_lost_backup else "Active"),
                            )
                            if lp.start_offset not in seen_part_starts:
                                seen_part_starts.add(lp.start_offset)
                                self.db.add_lost_partition(session_id, lp)
                                found_partitions.append(lp)

                # ── Phase 1b: Read-only SSD TRIM status note ──
                trim_report = check_trim_status(disk)
                notes.append(f"TRIM Status: {trim_report.summary}")
                if disk.usb_bridge_note:
                    notes.append(f"Bus Note: {disk.usb_bridge_note}")

                parsed_part_starts: Set[int] = set()

                def _parse_single_partition(lp: LostPartition) -> None:
                    if lp.start_offset in parsed_part_starts:
                        return
                    parsed_part_starts.add(lp.start_offset)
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
                        total_span,
                        f"Reconstructing {lp.filesystem} folders, deleted records & Recycle Bin at {lp.start_offset // (1024 * 1024)} MB...",
                    )
                    files: List[RecoverableFile] = []
                    vlabel = ""
                    if lp.filesystem == "NTFS":
                        vlabel, files = parse_ntfs_volume(
                            reader, bs,
                            progress_cb=lambda m, cnt: _emit("Parsing NTFS $MFT & $I30", total_scanned, total_span, m),
                            cancel_event=cancel_event,
                        )
                    elif lp.filesystem == "FAT32":
                        vlabel, files = parse_fat32_volume(
                            reader, bs,
                            progress_cb=lambda m, cnt: _emit("Parsing FAT32", total_scanned, total_span, m),
                            cancel_event=cancel_event,
                        )
                    elif lp.filesystem == "exFAT":
                        vlabel, files = parse_exfat_volume(
                            reader, bs,
                            progress_cb=lambda m, cnt: _emit("Parsing exFAT", total_scanned, total_span, m),
                            cancel_event=cancel_event,
                        )

                    if vlabel and not lp.label and lp.id is not None:
                        lp.label = vlabel
                        self.db.update_lost_partition_stats(
                            lp.id, lp.detected_files_count, lp.recoverable_files_count, label=vlabel
                        )
                    if files:
                        _record_files(files, part_obj=lp)
                        logger.info("Stored %d %s files from partition at %d", len(files), lp.filesystem, lp.start_offset)
                        _emit(
                            f"Indexed {lp.filesystem}",
                            total_scanned,
                            total_span,
                            f"Found {total_files:,} files so far...",
                        )

                # Instant EaseUS Phase 1b: Parse already-known partition table volumes right away
                for lp in list(found_partitions):
                    if _check_pause(last_offset, total_scanned, f"Quick parse {lp.filesystem}"):
                        break
                    _parse_single_partition(lp)

                # ── Phase 2: Lost Partition Search (when scanning entire disk in UNIFIED/LOST/DEEP/FULL_DISK) ──
                if (
                    target_partition is None
                    and mode in (ScanMode.UNIFIED, ScanMode.LOST_PARTITION, ScanMode.DEEP, ScanMode.FULL_DISK)
                    and not _check_pause(last_offset, total_scanned, "Before lost partition search")
                ):
                    new_lost, z_ratio = self._scan_for_lost_partitions(
                        reader,
                        seen_part_starts,
                        lambda b, tot, zmb, msg: _emit("Searching Lost Partitions", b, tot, msg, zmb),
                        cancel_event=cancel_event,
                        pause_cb=lambda off, done: _check_pause(off, done, "Lost partition scan"),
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
                    total_scanned = max(total_scanned, total_span if mode == ScanMode.LOST_PARTITION else 0)

                # Check overlapping partitions (e.g. new D: over old Windows 10 SSD partition)
                active_parts = [p for p in found_partitions if p.already_in_table]
                lost_parts = [p for p in found_partitions if not p.already_in_table]
                for ap in active_parts:
                    for lp in lost_parts:
                        if lp.start_offset < ap.end_offset and lp.end_offset > ap.start_offset:
                            overlap_msg = (
                                f"OVERLAP WARNING: Old {lp.filesystem} partition at {lp.start_offset // (1024*1024)} MB "
                                f"overlaps current table partition at {ap.start_offset // (1024*1024)} MB "
                                "(common after formatting/repartitioning/Windows reinstall). Overwritten sectors may be unrecoverable."
                            )
                            notes.append(overlap_msg)
                            if lp.id is not None:
                                lp.partition_status = "Deleted / Overlapped"
                                lp.estimated_history = "Overlapped by newer partition"
                                self.db.update_lost_partition_stats(
                                    lp.id, lp.detected_files_count, lp.recoverable_files_count,
                                    estimated_history=lp.estimated_history,
                                )

                # ── Phase 3: Filesystem Reconstruction for newly discovered lost partitions ──
                for lp in found_partitions:
                    if _check_pause(last_offset, total_scanned, f"Parsing {lp.filesystem}"):
                        break
                    _parse_single_partition(lp)

                # ── Phase 3b: Orphaned NTFS $MFT anchor fallback (when BOTH boot sectors are gone) ──
                if (
                    target_partition is None
                    and mode in (ScanMode.UNIFIED, ScanMode.LOST_PARTITION, ScanMode.DEEP, ScanMode.FULL_DISK)
                    and not _check_pause(last_offset, total_scanned, "Orphaned MFT scan")
                ):
                    known_mft_offsets = {lp.mft_offset for lp in found_partitions if lp.mft_offset is not None}
                    orphan_anchors = self._scan_for_orphaned_mft_anchors(reader, known_mft_offsets, cancel_event)
                    for mft_off in orphan_anchors:
                        if cancel_event and cancel_event.is_set():
                            break
                        _emit(
                            "Parsing Orphaned NTFS $MFT",
                            total_scanned,
                            total_span,
                            f"Recovering orphaned $MFT at {mft_off // (1024 * 1024)} MB (no boot sector)...",
                        )
                        inferred_start, orphan_files = parse_orphaned_mft_region(
                            reader, mft_off, sector_size=reader.sector_size, cancel_event=cancel_event
                        )
                        if orphan_files:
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
                                previous_drive_letter="Unknown",
                                partition_status="Orphaned $MFT (Boot Sectors Missing)",
                            )
                            self.db.add_lost_partition(session_id, lp)
                            found_partitions.append(lp)
                            _record_files(orphan_files, part_obj=lp)
                            notes.append(
                                f"Recovered {len(orphan_files)} file(s) from orphaned NTFS $MFT at offset {mft_off:,}"
                                + (f" (inferred partition start {inferred_start:,})." if inferred_start is not None else ".")
                            )

            # ── Phase 4: Deep / Unified / Full-Disk RAW File Signature Carving (Supports Checkpoint Resume!) ──
            if mode in (ScanMode.UNIFIED, ScanMode.DEEP, ScanMode.FULL_DISK) and not (cancel_event and cancel_event.is_set()):
                known_offsets = self.db.get_known_offsets(session_id)
                carved_count_box = [0]
                last_chk_time = [time.monotonic()]

                def _batch_insert(batch: List[RecoverableFile]) -> None:
                    n = _record_files(batch)
                    carved_count_box[0] += n

                def _carve_progress(done: int, tot: int, spd: float, _fcnt: int, zmb: float, msg: str, cur_off: int) -> None:
                    nonlocal last_offset, total_scanned
                    last_offset = cur_off
                    total_scanned = done
                    if time.monotonic() - last_chk_time[0] >= 5.0:
                        self.db.save_scan_checkpoint(
                            session_id=session_id,
                            scan_status="Running",
                            last_scanned_offset=cur_off,
                            total_bytes_scanned=done,
                            progress_percent=min(100.0, (done / max(1, tot)) * 100.0),
                            bad_sectors_count=len(reader.bad_sectors),
                            zeroed_ratio=zero_ratio,
                            found_folders_count=len(seen_folders),
                            recoverable_files_count=recoverable_files,
                            notes=notes,
                        )
                        last_chk_time[0] = time.monotonic()
                    _emit(
                        "Full Disk RAW Carving" if mode == ScanMode.FULL_DISK else "Deep RAW File Carving",
                        done, tot, msg, zmb,
                    )

                _, carve_zero_ratio = self.carver.carve(
                    reader,
                    start_offset=resume_offset if is_resuming else scan_start,
                    end_offset=scan_end,
                    skip_offsets=known_offsets,
                    progress_cb=_carve_progress,
                    batch_cb=_batch_insert,
                    cancel_event=cancel_event,
                    pause_event=pause_event,
                    total_span=total_span,
                    prior_scanned=max(0, (resume_offset - scan_start)) if is_resuming else 0,
                )
                last_offset = self.carver.last_offset
                zero_ratio = max(zero_ratio, carve_zero_ratio)
                notes.append(f"RAW carving recovered {carved_count_box[0]} additional file(s).")
                if not (cancel_event and cancel_event.is_set()):
                    total_scanned = total_span

            os_count = self.db.get_session_summary(session_id).os_files_count
            if os_count > 0:
                notes.append(
                    f"OS Filter: Flagged {os_count:,} Windows OS/system file(s) so you can focus on personal data."
                )

            bad = reader.get_bad_sector_tuples()
            if bad:
                self.db.add_bad_sectors(session_id, bad)
                notes.append(f"Encountered {len(bad)} unreadable/bad sector range(s).")

            was_stopped = bool(cancel_event and cancel_event.is_set())
            final_status = "Stopped" if was_stopped else "Completed"
            final_pct = min(100.0, (total_scanned / max(1, total_span)) * 100.0) if was_stopped else 100.0
            if was_stopped:
                notes.append(f"Scan stopped by user at offset {last_offset:,} ({final_pct:.1f}%). Can be resumed from Scan History.")
            if total_scanned == 0:
                total_scanned = min(total_span, 1024 * 1024)

            self.db.finalize_session(
                session_id=session_id,
                total_bytes_scanned=total_scanned,
                bad_sectors_count=len(bad),
                zeroed_ratio=zero_ratio,
                notes=notes,
                scan_status=final_status,
                progress_percent=final_pct,
                last_scanned_offset=last_offset,
                found_folders_count=len(seen_folders),
                recoverable_files_count=recoverable_files,
            )
            _emit(
                "Stopped (Checkpoint Saved)" if was_stopped else "Completed",
                total_scanned if was_stopped else total_span,
                total_span,
                f"Scan {final_status.lower()} — {total_files:,} files ({recoverable_files:,} recoverable candidates).",
            )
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
        pause_cb: Optional[Callable[[int, int], bool]] = None,
    ) -> Tuple[List[LostPartition], float]:
        """Scan every sector for lost NTFS/FAT32/exFAT primary & backup boot sectors."""
        total = reader.size_bytes
        found: List[LostPartition] = []
        seen = set(existing_starts)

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
            if pause_cb and pause_cb(pos, pos):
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
                for marker_id, marker in boot_markers:
                    search_from = 0
                    while True:
                        idx = chunk.find(marker, search_from)
                        if idx == -1:
                            break
                        search_from = idx + 1
                        if marker_id in (1, 2):
                            sec_rel = idx - 3
                        else:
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
                                    bs = None
                            if bs is None:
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

                        if bs is None or bs.start_offset in seen:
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
                                previous_drive_letter="Unknown",
                                estimated_history="Unknown",
                                partition_status="Deleted / Lost",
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
                    if any(km <= abs_off < km + 64 * 1024 * 1024 for km in known_sorted):
                        continue
                    has_neighbor = False
                    for step in (1024, 2048, 3072, 4096, 5120):
                        if rel + step + 4 <= len(chunk) and chunk[rel + step : rel + step + 4] == b"FILE":
                            has_neighbor = True
                            break
                    if not has_neighbor:
                        continue
                    if rel + 24 <= len(chunk):
                        first_attr = int.from_bytes(chunk[rel + 20 : rel + 22], "little")
                        if not (40 <= first_attr <= 960):
                            continue
                    anchors.append(abs_off)
                    skip_until = abs_off + 1024 * 1024
                    logger.info("Detected potential orphaned NTFS $MFT anchor at offset %d", abs_off)

            pos += len(chunk)

        return anchors
