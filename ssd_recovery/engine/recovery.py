"""Safe file recovery writer with physical-drive separation, folder restoration, and SHA-256."""

from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path
from typing import Callable, List, Optional

from ..database import RecoveryDatabase
from ..disk_io import ReadOnlyBlockReader, is_all_zero, open_disk_readonly
from ..models import DiskInfo, RecoverableFile, RecoveryResult
from ..safety import (
    SafetyViolationError,
    get_unique_destination_path,
    sanitize_filename,
    sanitize_relative_folder,
    verify_safe_destination,
)

logger = logging.getLogger("ssd_recovery.recovery")


class RecoveryWriter:
    """Safely extracts selected files to a DIFFERENT physical drive without overwriting."""

    def __init__(self, db: RecoveryDatabase, chunk_size: int = 1024 * 1024):
        self.db = db
        self.chunk_size = max(4096, chunk_size)

    def recover_files(
        self,
        session_id: int,
        source_disk: DiskInfo,
        files: List[RecoverableFile],
        destination_root: str | Path,
        preserve_folders: bool = True,
        progress_cb: Optional[Callable[[int, int, str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        reader_override: Optional[ReadOnlyBlockReader] = None,
        attempt_repair: bool = False,
    ) -> RecoveryResult:
        # Mandatory safety check: NEVER write recovered files onto source disk!
        is_safe, reason = verify_safe_destination(source_disk, destination_root)
        if not is_safe:
            raise SafetyViolationError(reason)

        dest_base = Path(destination_root).expanduser().resolve(strict=False)
        dest_base.mkdir(parents=True, exist_ok=True)

        owns_reader = reader_override is None
        reader = reader_override if reader_override is not None else open_disk_readonly(source_disk)
        result = RecoveryResult(total_requested=len(files))

        repair_exts = {"jpg", "jpeg", "png", "zip", "docx", "xlsx", "pptx", "odt", "ods", "odp", "mp4", "mov", "m4v", "3gp", "m4a"}
        try:
            for idx, rec in enumerate(files, start=1):
                if cancel_event and cancel_event.is_set():
                    logger.info("Recovery cancelled at file %d/%d", idx, len(files))
                    break

                if progress_cb:
                    progress_cb(idx - 1, len(files), rec.name, result.bytes_written)

                try:
                    out_path = self._build_output_path(dest_base, rec, preserve_folders)
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    # Never overwrite an existing recovered file!
                    out_path = get_unique_destination_path(out_path)

                    written, sha256_hex, zero_only, bad_hit = self._write_single_file(reader, rec, out_path)
                    repaired_note = ""
                    if (
                        attempt_repair
                        and not zero_only
                        and 0 < written <= 64 * 1024 * 1024
                        and rec.extension.lower().lstrip(".") in repair_exts
                    ):
                        from .repair import attempt_file_repair
                        rep = attempt_file_repair(out_path.read_bytes(), rec.extension)
                        if rep.repaired:
                            out_path.write_bytes(rep.data)
                            written = len(rep.data)
                            sha256_hex = hashlib.sha256(rep.data).hexdigest()
                            repaired_note = rep.summary

                    result.bytes_written += written
                    result.recovered_paths.append(str(out_path))

                    if zero_only and rec.size_bytes > 0:
                        status = "TRIM-Zeroed Warning"
                        msg = "Recovered bytes are all zeros (0x00) — likely TRIM-erased."
                        result.zeroed_warnings += 1
                        result.recovered_partial += 1
                    elif bad_hit:
                        status = "Partial (Bad Sector)"
                        msg = "One or more bad sectors were zero-padded during read."
                        result.recovered_partial += 1
                    elif repaired_note:
                        status = "Recovered (Header Repaired)"
                        msg = repaired_note
                        result.recovered_ok += 1
                    else:
                        status = "Recovered"
                        msg = "OK"
                        result.recovered_ok += 1

                    self.db.log_recovery(
                        session_id=session_id,
                        file_id=rec.id,
                        source_name=rec.full_virtual_path,
                        destination_path=str(out_path),
                        status=status,
                        bytes_written=written,
                        sha256=sha256_hex,
                        message=msg,
                    )
                except Exception as exc:
                    result.skipped_or_failed += 1
                    err_msg = f"{rec.full_virtual_path}: {exc}"
                    result.errors.append(err_msg)
                    logger.error("Failed recovering %s: %s", rec.full_virtual_path, exc)
                    self.db.log_recovery(
                        session_id=session_id,
                        file_id=rec.id,
                        source_name=rec.full_virtual_path,
                        destination_path="",
                        status="Failed",
                        bytes_written=0,
                        message=str(exc),
                    )

            if progress_cb:
                progress_cb(len(files), len(files), "Done", result.bytes_written)
            return result
        finally:
            if owns_reader:
                reader.close()

    def _build_output_path(
        self, dest_base: Path, rec: RecoverableFile, preserve_folders: bool
    ) -> Path:
        safe_name = sanitize_filename(rec.name, fallback=f"file_{rec.id or 0}.{rec.extension or 'bin'}")
        if preserve_folders and rec.folder_path:
            rel_folder = sanitize_relative_folder(rec.folder_path)
            return dest_base / rel_folder / safe_name
        return dest_base / safe_name

    def _write_single_file(
        self, reader: ReadOnlyBlockReader, rec: RecoverableFile, out_path: Path
    ) -> tuple[int, str, bool, bool]:
        sha = hashlib.sha256()
        written = 0
        remaining = rec.size_bytes
        all_zero_so_far = True
        bad_before = len(reader.bad_sectors)

        # Case 1: NTFS resident data stored directly inside $MFT
        if rec.resident_data is not None:
            data = rec.resident_data[:remaining] if remaining >= 0 else rec.resident_data
            with open(out_path, "wb") as fp:
                fp.write(data)
            sha.update(data)
            all_zero = len(data) > 0 and is_all_zero(data)
            return len(data), sha.hexdigest(), all_zero, False

        # Case 2: 0-byte empty file
        if rec.size_bytes == 0:
            out_path.write_bytes(b"")
            return 0, sha.hexdigest(), False, False

        # Case 3: Non-resident extents / carved contiguous run
        runs = rec.data_runs
        if not runs:
            raise ValueError("No data runs recorded for this file (metadata only).")

        with open(out_path, "wb") as fp:
            for run in runs:
                if remaining <= 0:
                    break
                run_need = min(run.length_bytes, remaining)
                if run.is_sparse or run.disk_offset < 0:
                    left = run_need
                    while left > 0:
                        step = min(self.chunk_size, left)
                        z = b"\x00" * step
                        fp.write(z)
                        sha.update(z)
                        written += step
                        remaining -= step
                        left -= step
                    continue

                run_pos = 0
                while run_pos < run_need and remaining > 0:
                    step = min(self.chunk_size, run_need - run_pos, remaining)
                    chunk = reader.read_at(run.disk_offset + run_pos, step, allow_bad_sectors=True)
                    if not chunk:
                        break
                    fp.write(chunk)
                    sha.update(chunk)
                    if all_zero_so_far and not is_all_zero(chunk):
                        all_zero_so_far = False
                    written += len(chunk)
                    remaining -= len(chunk)
                    run_pos += len(chunk)

        bad_hit = len(reader.bad_sectors) > bad_before
        return written, sha.hexdigest(), all_zero_so_far, bad_hit
