"""High-speed sector-aligned RAW file carving engine with C++ acceleration and TRIM reporting."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, List, Optional, Set, Tuple

from ..disk_io import ReadOnlyBlockReader
from ..models import DataRun, RecoverableFile, RecoverySource, categorize_extension
from .native_accel import get_native_scanner
from .signatures import SIGNATURES, SIG_BY_ID

logger = logging.getLogger("ssd_recovery.carver")


class FileCarver:
    """Scans raw disk sectors for known file headers and carves complete contiguous files."""

    def __init__(self, chunk_size: int = 4 * 1024 * 1024):
        self.chunk_size = max(512 * 1024, chunk_size)
        self.native = get_native_scanner()

    def carve(
        self,
        reader: ReadOnlyBlockReader,
        start_offset: int = 0,
        end_offset: Optional[int] = None,
        skip_offsets: Optional[Set[int]] = None,
        progress_cb: Optional[Callable[[int, int, float, int, float, str], None]] = None,
        batch_cb: Optional[Callable[[List[RecoverableFile]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[List[RecoverableFile], float]:
        """Carve files in [start_offset, end_offset).

        Returns (carved_files, zero_blocks_ratio).
        """
        total_disk = reader.size_bytes
        if end_offset is None or end_offset > total_disk:
            end_offset = total_disk
        start_offset = max(0, (start_offset // 512) * 512)
        total_to_scan = max(0, end_offset - start_offset)
        if total_to_scan <= 0:
            return [], 1.0

        skip = set(skip_offsets or ())
        # Patterns for fast scanner (header_offset == 0 scanned at stride 512; MP4 ftyp offset 4 checked separately)
        patterns_zero = [(s.sig_id, s.header) for s in SIGNATURES if s.header_offset == 0]
        # Avoid duplicate scans of identical "RIFF" headers in the native pass
        seen_pat = {}
        dedup_patterns: List[Tuple[int, bytes]] = []
        for sid, pat in patterns_zero:
            if pat not in seen_pat:
                seen_pat[pat] = sid
                dedup_patterns.append((sid, pat))
        # Deduplicated RIFF disambiguation
        riff_sig_ids = [s.sig_id for s in SIGNATURES if s.header == b"RIFF"]
        ftyp_sigs = [s for s in SIGNATURES if s.header == b"ftyp"]

        results: List[RecoverableFile] = []
        batch_buf: List[RecoverableFile] = []
        seen_found_offsets: Set[int] = set()
        zero_blocks = 0
        total_blocks = 0
        pos = start_offset
        scanned = 0
        file_counter = 1
        t0 = time.monotonic()

        logger.info(
            "Starting RAW file carving [%d..%d] (native C++=%s)",
            start_offset, end_offset, self.native.available,
        )

        while pos < end_offset:
            if cancel_event and cancel_event.is_set():
                logger.info("Carving cancelled at offset %d", pos)
                break
            to_read = min(self.chunk_size, end_offset - pos)
            chunk = reader.read_at(pos, to_read, allow_bad_sectors=True)
            if not chunk:
                break

            # Count all-zero (TRIM-erased) 4KB blocks accurately
            n_blk = (len(chunk) + 4095) // 4096
            total_blocks += n_blk
            z_blk = self.native.count_zero_blocks(chunk, 4096)
            zero_blocks += z_blk

            # If the ENTIRE chunk is zero (common on TRIM'd SSDs), skip signature scanning!
            if z_blk < n_blk:
                hits = self.native.scan_signatures(chunk, dedup_patterns, stride=512, max_hits=32768)
                # Also scan MP4/MOV "ftyp" at sector_start + 4
                ftyp_pos = 4
                while ftyp_pos + 12 <= len(chunk):
                    idx = chunk.find(b"ftyp", ftyp_pos)
                    if idx == -1:
                        break
                    if (idx - 4) % 512 == 0:
                        for fs in ftyp_sigs:
                            hits.append((idx - 4, fs.sig_id))
                    ftyp_pos = idx + 4

                hits.sort(key=lambda x: x[0])

                for rel_off, sig_id in hits:
                    abs_off = pos + rel_off
                    if abs_off in skip or abs_off in seen_found_offsets:
                        continue
                    hdr_slice = chunk[rel_off : rel_off + 64]
                    if len(hdr_slice) < 8:
                        continue

                    candidate_ids = riff_sig_ids if hdr_slice[0:4] == b"RIFF" else [sig_id]
                    for cid in candidate_ids:
                        sig = SIG_BY_ID.get(cid)
                        if sig is None:
                            continue
                        if sig.sub_check and not sig.sub_check(hdr_slice):
                            continue

                        found = None
                        if sig.size_finder:
                            found = sig.size_finder(reader, abs_off, sig.max_size)
                        if found is None:
                            continue
                        file_size, ext, prob = found
                        if file_size <= 0:
                            continue

                        seen_found_offsets.add(abs_off)
                        cat = categorize_extension(ext).value
                        folder = f"RAW_Carved/{cat}/{ext.upper()}"
                        name = f"carved_{file_counter:06d}_{abs_off // 512}.{ext}"
                        file_counter += 1

                        status = "Good" if prob >= 75 else ("Partial" if prob >= 40 else "Poor")
                        rec = RecoverableFile(
                            name=name,
                            extension=ext,
                            category=cat,
                            folder_path=folder,
                            size_bytes=file_size,
                            source=RecoverySource.RAW_CARVE.value,
                            filesystem="RAW",
                            status=status,
                            probability=prob,
                            is_deleted=True,
                            disk_offset=abs_off,
                            notes=f"Carved by {sig.name} signature at LBA {abs_off // reader.sector_size:,}.",
                            data_runs=[DataRun(disk_offset=abs_off, length_bytes=file_size)],
                        )
                        results.append(rec)
                        batch_buf.append(rec)
                        if batch_cb and len(batch_buf) >= 200:
                            batch_cb(batch_buf)
                            batch_buf = []
                        break

            pos += len(chunk)
            scanned += len(chunk)

            if progress_cb:
                elapsed = max(0.001, time.monotonic() - t0)
                speed = (scanned / (1024 * 1024)) / elapsed
                zero_mb = (zero_blocks * 4096) / (1024 * 1024)
                progress_cb(
                    scanned,
                    total_to_scan,
                    speed,
                    len(results),
                    zero_mb,
                    f"Deep scanning & carving LBA {pos // reader.sector_size:,}...",
                )

        if batch_cb and batch_buf:
            batch_cb(batch_buf)

        zero_ratio = zero_blocks / max(1, total_blocks)
        logger.info(
            "RAW carving complete: %d files carved, zero_blocks_ratio=%.1f%%",
            len(results), zero_ratio * 100.0,
        )
        return results, zero_ratio
