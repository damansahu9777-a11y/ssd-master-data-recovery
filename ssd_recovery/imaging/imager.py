"""Safe sector-by-sector read-only disk imager with bad-sector handling and SHA-256."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..disk_io import ReadOnlyBlockReader, open_disk_readonly
from ..models import DiskInfo
from ..safety import SafetyViolationError, verify_safe_image_target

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


class DiskImager:
    """Creates a forensically sound raw (.img/.dd) copy of a physical disk or image."""

    def __init__(self, chunk_size: int = 1024 * 1024):
        self.chunk_size = max(512, chunk_size)

    def create_image(
        self,
        source_disk: DiskInfo,
        output_path: str | Path,
        progress_cb: Optional[Callable[[int, int, float, int, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        reader_override: Optional[ReadOnlyBlockReader] = None,
    ) -> ImageResult:
        out = Path(output_path).expanduser().resolve(strict=False)
        is_safe, msg = verify_safe_image_target(source_disk, out)
        if not is_safe:
            raise SafetyViolationError(msg)

        out.parent.mkdir(parents=True, exist_ok=True)
        map_path = out.with_suffix(out.suffix + ".map.json")
        owns_reader = reader_override is None
        reader = reader_override if reader_override is not None else open_disk_readonly(source_disk)

        total = reader.size_bytes or source_disk.size_bytes
        copied = 0
        zero_chunks = 0
        total_chunks = 0
        sha = hashlib.sha256()
        start_time = time.monotonic()
        cancelled = False

        logger.info("Starting read-only disk image: %s -> %s (%d bytes)", source_disk.device_id, out, total)

        try:
            with open(out, "wb") as fp:
                offset = 0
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
                    sha.update(data)
                    copied += len(data)
                    offset += len(data)
                    total_chunks += 1
                    if data == bytes(len(data)):
                        zero_chunks += 1

                    if progress_cb:
                        elapsed = max(0.001, time.monotonic() - start_time)
                        speed = (copied / (1024 * 1024)) / elapsed
                        progress_cb(
                            copied,
                            total,
                            speed,
                            len(reader.bad_sectors),
                            f"Imaging sector {offset // reader.sector_size:,}...",
                        )

            bad_list = reader.get_bad_sector_tuples()
            zero_frac = zero_chunks / max(1, total_chunks)
            elapsed = time.monotonic() - start_time
            digest = sha.hexdigest() if not cancelled else ""

            map_data = {
                "source_device": source_disk.device_id,
                "source_model": source_disk.model,
                "disk_size_bytes": total,
                "sector_size": reader.sector_size,
                "bytes_copied": copied,
                "cancelled": cancelled,
                "sha256": digest,
                "zero_blocks_ratio": round(zero_frac, 4),
                "bad_sectors": [
                    {"offset": o, "length": l, "error": e} for o, l, e in bad_list
                ],
            }
            map_path.write_text(json.dumps(map_data, indent=2), encoding="utf-8")

            logger.info(
                "Disk image finished: %d bytes copied, %d bad sectors, zero_ratio=%.2f%%, sha256=%s",
                copied,
                len(bad_list),
                zero_frac * 100.0,
                digest[:16],
            )
            return ImageResult(
                output_path=str(out),
                map_path=str(map_path),
                bytes_copied=copied,
                bad_sectors_count=len(bad_list),
                zero_blocks_ratio=zero_frac,
                sha256=digest,
                elapsed_seconds=elapsed,
                cancelled=cancelled,
            )
        finally:
            if owns_reader:
                reader.close()
