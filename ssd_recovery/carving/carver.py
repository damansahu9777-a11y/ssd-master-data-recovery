"""High-speed sector-aligned RAW file carving engine with C++ acceleration, pause/resume, and deduplication."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple

from ..disk_io import ReadOnlyBlockReader
from ..models import DataRun, RecoverableFile, RecoverySource, categorize_extension
from .native_accel import get_native_scanner
from .signatures import SIGNATURES, SIG_BY_ID

logger = logging.getLogger("ssd_recovery.carver")


class FileCarver:
    """Scans raw disk sectors for known file headers, validates structure, and deduplicates."""

    def __init__(self, chunk_size: int = 16 * 1024 * 1024):
        self.chunk_size = max(512 * 1024, chunk_size)
        self.native = get_native_scanner()

    def carve(
        self,
        reader: ReadOnlyBlockReader,
        start_offset: int = 0,
        end_offset: Optional[int] = None,
        skip_offsets: Optional[Set[int]] = None,
        progress_cb: Optional[Callable[[int, int, float, int, float, str, int], None]] = None,
        batch_cb: Optional[Callable[[List[RecoverableFile]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
        total_span: Optional[int] = None,
        prior_scanned: int = 0,
    ) -> Tuple[List[RecoverableFile], float, int]:
        """Carve files in [start_offset, end_offset).

        Returns (carved_files, zero_blocks_ratio, last_scanned_offset).
        """
        total_disk = reader.size_bytes
        if end_offset is None or end_offset > total_disk:
            end_offset = total_disk
        start_offset = max(0, (start_offset // 512) * 512)
        total_to_scan = total_span if total_span is not None else max(0, end_offset - start_offset)
        self.last_offset = start_offset
        if start_offset >= end_offset:
            return [], 0.0

        skip = set(skip_offsets or ())
        patterns_zero = [(s.sig_id, s.header) for s in SIGNATURES if s.header_offset == 0]
        seen_pat = {}
        dedup_patterns: List[Tuple[int, bytes]] = []
        for sid, pat in patterns_zero:
            if pat not in seen_pat:
                seen_pat[pat] = sid
                dedup_patterns.append((sid, pat))
        riff_sig_ids = [s.sig_id for s in SIGNATURES if s.header == b"RIFF"]
        offset_sigs = [s for s in SIGNATURES if s.header_offset > 0]

        results: List[RecoverableFile] = []
        batch_buf: List[RecoverableFile] = []
        seen_found_offsets: Set[int] = set()
        # Track (content_hash_64k, size) -> first carved filename to mark duplicates honestly
        seen_hashes: Dict[Tuple[str, int], str] = {}
        zero_blocks = 0
        total_blocks = 0
        pos = start_offset
        scanned = prior_scanned
        file_counter = 1
        t0 = time.monotonic()
        last_emit = 0.0
        paused_total = 0.0

        logger.info(
            "Starting RAW file carving [%d..%d] (chunk=%d MB, native C++=%s)",
            start_offset, end_offset, self.chunk_size // (1024 * 1024), self.native.available,
        )

        while pos < end_offset:
            if cancel_event and cancel_event.is_set():
                logger.info("Carving cancelled/stopped at offset %d", pos)
                break
            if pause_event and pause_event.is_set():
                p_start = time.monotonic()
                while pause_event.is_set() and not (cancel_event and cancel_event.is_set()):
                    time.sleep(0.1)
                paused_total += time.monotonic() - p_start
                if cancel_event and cancel_event.is_set():
                    break

            to_read = min(self.chunk_size, end_offset - pos)
            chunk = reader.read_at(pos, to_read, allow_bad_sectors=True)
            if not chunk:
                break

            n_blk = (len(chunk) + 4095) // 4096
            total_blocks += n_blk
            z_blk = self.native.count_zero_blocks(chunk, 4096)
            zero_blocks += z_blk

            if z_blk < n_blk:
                hits = self.native.scan_signatures(chunk, dedup_patterns, stride=512, max_hits=32768)
                # Fast C-level scan for offset headers (e.g. MP4 "ftyp" at +4, TAR "ustar" at +257)
                for osig in offset_sigs:
                    search_pos = osig.header_offset
                    hdr = osig.header
                    hdr_off = osig.header_offset
                    clen = len(chunk)
                    while search_pos + len(hdr) <= clen:
                        idx = chunk.find(hdr, search_pos)
                        if idx == -1:
                            break
                        sec_start = idx - hdr_off
                        if sec_start >= 0 and (sec_start & 511) == 0:
                            hits.append((sec_start, osig.sig_id))
                            search_pos = idx + 512
                        else:
                            search_pos = idx + 1

                if hits:
                    hits.sort(key=lambda x: x[0])
                    chunk_len = len(chunk)

                    for rel_off, sig_id in hits:
                        abs_off = pos + rel_off
                        if abs_off in skip or abs_off in seen_found_offsets:
                            continue
                        if chunk_len - rel_off < 8:
                            continue
                        hdr_slice = chunk[rel_off : rel_off + 64]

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

                            # Lightweight 64KB fingerprint for duplicate detection
                            sample_len = min(file_size, 65536)
                            sample_bytes = (
                                chunk[rel_off : rel_off + sample_len]
                                if rel_off + sample_len <= chunk_len
                                else reader.read_at(abs_off, sample_len)
                            )
                            fp_hash = hashlib.sha256(sample_bytes).hexdigest()[:24]
                            dup_key = (fp_hash, file_size)
                            is_dup = dup_key in seen_hashes
                            dup_of = seen_hashes.get(dup_key, "")
                            if not is_dup:
                                seen_hashes[dup_key] = name

                            status = "Good" if prob >= 75 else ("Partial" if prob >= 40 else "Poor")
                            note_text = f"Carved by {sig.name} signature at LBA {abs_off // reader.sector_size:,}."
                            if is_dup:
                                note_text += f" (Duplicate content of {dup_of})"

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
                                notes=note_text,
                                data_runs=[DataRun(disk_offset=abs_off, length_bytes=file_size)],
                                is_duplicate=is_dup,
                                duplicate_of=dup_of,
                                content_hash=fp_hash,
                            )
                            results.append(rec)
                            batch_buf.append(rec)
                            if batch_cb and len(batch_buf) >= 500:
                                batch_cb(batch_buf)
                                batch_buf = []
                            break

            pos += len(chunk)
            scanned += len(chunk)

            if progress_cb:
                now = time.monotonic()
                if (now - last_emit >= 0.08) or pos >= end_offset:
                    last_emit = now
                    elapsed = max(0.001, now - t0 - paused_total)
                    speed = ((scanned - prior_scanned) / (1024 * 1024)) / elapsed if scanned > prior_scanned else 0.0
                    zero_mb = (zero_blocks * 4096) / (1024 * 1024)
                    progress_cb(
                        scanned,
                        total_to_scan,
                        speed,
                        len(results),
                        zero_mb,
                        f"Deep scanning & carving LBA {pos // reader.sector_size:,}...",
                        pos,
                    )

        if batch_cb and batch_buf:
            batch_cb(batch_buf)

        self.last_offset = pos
        zero_ratio = zero_blocks / max(1, total_blocks)
        logger.info(
            "RAW carving complete: %d files carved (last_offset=%d, zero_blocks_ratio=%.1f%%)",
            len(results), pos, zero_ratio * 100.0,
        )
        return results, zero_ratio
