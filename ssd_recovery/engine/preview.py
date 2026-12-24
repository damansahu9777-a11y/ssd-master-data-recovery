"""Read-only preview engine for recoverable photos, videos (via optional ffmpeg), text, and hex."""

from __future__ import annotations

import io
import logging
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..disk_io import ReadOnlyBlockReader, is_all_zero
from ..models import RecoverableFile

logger = logging.getLogger("ssd_recovery.preview")

IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff"}
VIDEO_EXTS = {"mp4", "mov", "avi", "mkv", "m4v", "webm", "wmv", "3gp"}
TEXT_EXTS = {"txt", "csv", "log", "md", "json", "xml", "html", "ini", "py"}

MAX_PREVIEW_READ = 20 * 1024 * 1024  # 20 MB cap for safe previews


@dataclass
class PreviewData:
    kind: str                  # "image", "video_frame", "text", "hex", "zeroed", "error"
    image_bytes: Optional[bytes] = None
    text_content: str = ""
    hex_dump: str = ""
    summary: str = ""


def read_file_sample(
    reader: ReadOnlyBlockReader, rec: RecoverableFile, max_bytes: int = MAX_PREVIEW_READ
) -> bytes:
    """Safely read up to max_bytes of a RecoverableFile directly from the read-only disk reader."""
    if rec.resident_data is not None:
        return rec.resident_data[:max_bytes]
    if rec.size_bytes <= 0 or not rec.data_runs:
        return b""
    need = min(rec.size_bytes, max_bytes)
    parts = []
    got = 0
    for run in rec.data_runs:
        if got >= need:
            break
        take = min(run.length_bytes, need - got)
        if run.is_sparse or run.disk_offset < 0:
            parts.append(b"\x00" * take)
        else:
            chunk = reader.read_at(run.disk_offset, take, allow_bad_sectors=True)
            if not chunk:
                break
            parts.append(chunk)
        got += take
    return b"".join(parts)


def format_hex_dump(data: bytes, base_offset: int = 0, max_bytes: int = 512) -> str:
    sample = data[:max_bytes]
    lines = []
    for i in range(0, len(sample), 16):
        chunk = sample[i : i + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk)
        lines.append(f"{base_offset + i:08X}  {hex_part:<47}  |{ascii_part}|")
    return "\n".join(lines) if lines else "(empty)"


def build_preview(reader: ReadOnlyBlockReader, rec: RecoverableFile) -> PreviewData:
    ext = rec.extension.lower().lstrip(".")
    sample = read_file_sample(reader, rec, max_bytes=MAX_PREVIEW_READ if ext in (IMAGE_EXTS | VIDEO_EXTS) else 65536)
    hex_text = format_hex_dump(sample, base_offset=rec.disk_offset, max_bytes=512)

    if not sample:
        return PreviewData(kind="error", hex_dump=hex_text, summary="No data available to preview.")

    if is_all_zero(sample[: min(4096, len(sample))]) and is_all_zero(sample):
        return PreviewData(
            kind="zeroed",
            hex_dump=hex_text,
            summary="ALL ZEROS (0x00): This file's data blocks appear TRIM-erased or wiped on the SSD.",
        )

    # Photo preview via Pillow
    if ext in IMAGE_EXTS:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(sample)) as img:
                orig_w, orig_h = img.size
                img_mode = img.mode
                thumb = img.convert("RGB")
                thumb.thumbnail((720, 480))
                out = io.BytesIO()
                thumb.save(out, format="PNG")
                return PreviewData(
                    kind="image",
                    image_bytes=out.getvalue(),
                    hex_dump=hex_text,
                    summary=f"Image Preview: {orig_w}×{orig_h} px ({img_mode})",
                )
        except Exception as exc:
            return PreviewData(
                kind="hex",
                hex_dump=hex_text,
                summary=f"Could not decode image preview ({exc}). File may be partial or corrupted.",
            )

    # Video preview via ffmpeg (if installed on system)
    if ext in VIDEO_EXTS:
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            try:
                with tempfile.TemporaryDirectory() as tmpdir:
                    vid_path = Path(tmpdir) / f"sample.{ext}"
                    frame_path = Path(tmpdir) / "frame.png"
                    vid_path.write_bytes(sample)
                    proc = subprocess.run(
                        [
                            ffmpeg_bin, "-y", "-v", "error",
                            "-i", str(vid_path),
                            "-ss", "0.5", "-frames:v", "1",
                            str(frame_path),
                        ],
                        capture_output=True,
                        timeout=8,
                    )
                    if proc.returncode == 0 and frame_path.is_file():
                        return PreviewData(
                            kind="video_frame",
                            image_bytes=frame_path.read_bytes(),
                            hex_dump=hex_text,
                            summary="Video frame extracted (read-only sample).",
                        )
            except Exception as exc:
                logger.debug("ffmpeg preview failed for %s: %s", rec.name, exc)
        return PreviewData(
            kind="hex",
            hex_dump=hex_text,
            summary=(
                "Video container header detected. Install ffmpeg to enable video frame thumbnails."
                if not ffmpeg_bin
                else "Could not extract video frame from sample (file may be partial/moov atom at end)."
            ),
        )

    # Plain text preview
    if ext in TEXT_EXTS:
        text = sample[:16384].decode("utf-8", errors="replace")
        return PreviewData(
            kind="text",
            text_content=text,
            hex_dump=hex_text,
            summary=f"Text preview (first {min(len(sample), 16384):,} bytes)",
        )

    # Default hex + metadata summary
    return PreviewData(
        kind="hex",
        hex_dump=hex_text,
        summary=f"{rec.filesystem} • {ext.upper() or 'BIN'} • Recovery probability: {rec.probability}%",
    )
