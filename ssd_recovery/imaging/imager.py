"""Safe sector-by-sector read-only disk imager with resume, bad-sector map, and SHA-256 verification."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from ..disk_io import ReadOnlyBlockReader, open_disk_readonly
from ..models import DiskInfo
from ..safety import SafetyViolationError, verify_safe_destination, verify_safe_image_target

logger = logging.getLogger("ssd_recovery.imaging")


@dataclass
class ImageResult:
    output_path: str
    map_path: str
    bytes_copied: int
    bad_sectors_count: int
    zero_blocks_ratio: float
    sha256: str
    elapsed_seconds: float
    cancelled: bool = False
    resumed: bool = False
    verified: bool = False


def verify_image_sha256(
    image_path: str | Path,
    expected_sha256: str = "",
    chunk_size: int = 4 * 1024 * 1024,
) -> Tuple[bool, str]:
    """Compute SHA-256 of a saved disk image and compare with expected digest (or mapfile)."""
    path = Path(image_path).expanduser().resolve()
    if not path.is_file():
        return False, f"Image file not found: {path}"
    if not expected_sha256:
        map_path = path.with_suffix(path.suffix + ".map.json")
        if map_path.is_file():
            try:
                data = json.loads(map_path.read_text(encoding="utf-8"))
                expected_sha256 = str(data.get("sha256") or "")
            except Exception as exc:
                return False, f"Could not read mapfile: {exc}"
    if not expected_sha256:
        return False, "No SHA-256 checksum recorded in mapfile (image may have been cancelled or incomplete)."

    sha = hashlib.sha256()
    with open(path, "rb") as fp:
        while True:
            chunk = fp.read(chunk_size)
            if not chunk:
                break
            sha.update(chunk)
    actual = sha.hexdigest()
    ok = actual.lower() == expected_sha256.lower()
    return ok, actual


class DiskImager:
    """Creates (and resumes!) a forensically sound raw (.img/.dd) copy of a physical disk."""

    def __init__(self, chunk_size: int = 1024 * 1024):
        self.chunk_size = max(512, chunk_size)

    def _save_map(
        self,
        map_path: Path,
        source_disk: DiskInfo,
        total: int,
        sector_size: int,
        copied: int,
        cancelled: bool,
        digest: str,
        zero_frac: float,
        bad_list: List[Dict],
    ) -> None:
        map_data = {
            "source_device": source_disk.device_id,
            "source_model": source_disk.model,
            "disk_size_bytes": total,
            "sector_size": sector_size,
            "bytes_copied": copied,
            "cancelled": cancelled,
            "complete": (not cancelled and copied >= total),
            "sha256": digest,
            "zero_blocks_ratio": round(zero_frac, 4),
            "bad_sectors": bad_list,
        }
        tmp_map = map_path.with_suffix(map_path.suffix + ".tmp")
        tmp_map.write_text(json.dumps(map_data, indent=2), encoding="utf-8")
        os.replace(tmp_map, map_path)

    def create_image(
        self,
        source_disk: DiskInfo,
        output_path: str | Path,
        progress_cb: Optional[Callable[[int, int, float, int, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        reader_override: Optional[ReadOnlyBlockReader] = None,
        resume: bool = False,
        verify_after: bool = False,
    ) -> ImageResult:
        out = Path(output_path).expanduser().resolve(strict=False)
        map_path = out.with_suffix(out.suffix + ".map.json")

        prior_bad: List[Dict] = []
        start_offset = 0
        resumed = False

        if resume and out.is_file() and map_path.is_file():
            # Ensure destination is still on a different physical drive!
            is_safe, msg = verify_safe_destination(source_disk, out.parent)
            if not is_safe:
                raise SafetyViolationError(msg)
            meta = json.loads(map_path.read_text(encoding="utf-8"))
            recorded_bytes = int(meta.get("bytes_copied") or 0)
            actual_bytes = out.stat().st_size
            # Resume strictly from the smaller of recorded_bytes and actual file size
            start_offset = min(recorded_bytes, actual_bytes)
            prior_bad = list(meta.get("bad_sectors") or [])
            resumed = start_offset > 0
            if resumed:
                logger.info("Resuming disk image %s from byte offset %d", out, start_offset)
        else:
            is_safe, msg = verify_safe_image_target(source_disk, out)
            if not is_safe:
                raise SafetyViolationError(msg)

        out.parent.mkdir(parents=True, exist_ok=True)
        owns_reader = reader_override is None
        reader = reader_override if reader_override is not None else open_disk_readonly(source_disk)

        total = reader.size_bytes or source_disk.size_bytes
        copied = start_offset
        zero_chunks = 0
        total_chunks = 0
        cancelled = False
        start_time = time.monotonic()

        logger.info(
            "Starting read-only disk image (resume=%s): %s -> %s (%d bytes)",
            resumed, source_disk.device_id, out, total,
        )

        try:
            mode = "r+b" if resumed else "wb"
            with open(out, mode) as fp:
                if resumed:
                    fp.truncate(start_offset)
                    fp.seek(start_offset, os.SEEK_SET)

                offset = start_offset
                chunks_since_map = 0
                while offset < total:
                    if cancel_event and cancel_event.is_set():
                        cancelled = True
                        logger.warning("Disk imaging cancelled by user at offset %d", offset)
                        break
                    to_read = min(self.chunk_size, total - offset)
                    data = reader.read_at(offset, to_read, allow_bad_sectors=True)
                    if not data:
                        break
                    fp.write(data)
                    copied += len(data)
                    offset += len(data)
                    total_chunks += 1
                    chunks_since_map += 1
                    if data == bytes(len(data)):
                        zero_chunks += 1

                    # Flush checkpoint map every 16 chunks so resume works after unexpected disconnect
                    if chunks_since_map >= 16:
                        fp.flush()
                        cur_bad = prior_bad + [
                            {"offset": o, "length": l, "error": e} for o, l, e in reader.get_bad_sector_tuples()
                        ]
                        self._save_map(
                            map_path, source_disk, total, reader.sector_size,
                            copied, False, "", zero_chunks / max(1, total_chunks), cur_bad,
                        )
                        chunks_since_map = 0

                    if progress_cb:
                        elapsed = max(0.001, time.monotonic() - start_time)
                        speed = ((copied - start_offset) / (1024 * 1024)) / elapsed
                        progress_cb(
                            copied,
                            total,
                            speed,
                            len(prior_bad) + len(reader.bad_sectors),
                            f"{'Resuming' if resumed else 'Imaging'} sector {offset // reader.sector_size:,}...",
                        )

            all_bad = prior_bad + [
                {"offset": o, "length": l, "error": e} for o, l, e in reader.get_bad_sector_tuples()
            ]
            zero_frac = zero_chunks / max(1, total_chunks)
            digest = ""
            verified = False

            if not cancelled:
                # Compute full SHA-256 over the saved image file (handles both fresh & resumed images accurately!)
                if progress_cb:
                    progress_cb(copied, total, 0.0, len(all_bad), "Computing SHA-256 verification digest...")
                sha = hashlib.sha256()
                with open(out, "rb") as vfp:
                    while True:
                        buf = vfp.read(4 * 1024 * 1024)
                        if not buf:
                            break
                        sha.update(buf)
                digest = sha.hexdigest()
                if verify_after:
                    ok, _ = verify_image_sha256(out, digest)
                    verified = ok

            self._save_map(
                map_path, source_disk, total, reader.sector_size,
                copied, cancelled, digest, zero_frac, all_bad,
            )

            elapsed = time.monotonic() - start_time
            logger.info(
                "Disk image finished: %d bytes, %d bad sectors, resumed=%s, sha256=%s",
                copied, len(all_bad), resumed, digest[:16],
            )
            return ImageResult(
                output_path=str(out),
                map_path=str(map_path),
                bytes_copied=copied,
                bad_sectors_count=len(all_bad),
                zero_blocks_ratio=zero_frac,
                sha256=digest,
                elapsed_seconds=elapsed,
                cancelled=cancelled,
                resumed=resumed,
                verified=verified,
            )
        finally:
            if owns_reader:
                reader.close()
