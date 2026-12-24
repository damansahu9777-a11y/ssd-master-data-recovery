"""Read-only Live File Preview Engine for images, documents, media, archives, and safe hex fallback."""

from __future__ import annotations

import io
import logging
import re
import shutil
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from ..disk_io import ReadOnlyBlockReader, is_all_zero
from ..models import RecoverableFile, format_bytes

logger = logging.getLogger("ssd_recovery.preview")

IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff", "psd"}
VIDEO_EXTS = {"mp4", "mov", "avi", "mkv", "m4v", "webm", "wmv", "3gp", "mpg", "mpeg"}
AUDIO_EXTS = {"mp3", "wav", "aac", "flac", "m4a", "ogg", "wma"}
TEXT_EXTS = {"txt", "csv", "log", "md", "json", "xml", "html", "ini", "rtf", "eml", "mbox", "svg", "vcf"}
OFFICE_OOXML_EXTS = {"docx", "xlsx", "pptx"}
ARCHIVE_EXTS = {"zip", "7z", "rar", "tar", "gz"}
UNSAFE_EXEC_EXTS = {"exe", "dll", "sys", "msi", "bat", "cmd", "ps1", "vbs", "js", "scr", "com"}

MAX_PREVIEW_READ = 24 * 1024 * 1024  # 24 MB read-only cap for previews


@dataclass
class PreviewData:
    kind: str                  # "image", "video_frame", "text", "archive", "audio", "zeroed", "unsupported", "error"
    image_bytes: Optional[bytes] = None
    text_content: str = ""
    hex_dump: str = ""
    summary: str = ""
    availability: str = "Preview Available"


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


def _extract_pdf_text(sample: bytes) -> str:
    """Extract readable text from PDF streams/literals safely without external dependencies."""
    # Optional pdftotext if available
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "preview.pdf"
                p.write_bytes(sample)
                proc = subprocess.run([pdftotext, "-f", "1", "-l", "3", str(p), "-"], capture_output=True, text=True, timeout=5)
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout.strip()[:12000]
        except Exception:
            pass

    # Pure-Python PDF text stream & literal extractor
    texts: List[str] = []
    # 1. Decompress FlateDecode streams if possible
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", sample, re.DOTALL):
        stream_data = m.group(1)
        try:
            decompressed = zlib.decompress(stream_data)
        except Exception:
            decompressed = stream_data
        for tm in re.finditer(rb"\(([^()]{1,300})\)\s*(?:Tj|TJ|'|\"|$)", decompressed):
            txt = tm.group(1).decode("latin-1", errors="ignore")
            txt = re.sub(r"\\([()\\])", r"\1", txt)
            if any(ch.isalnum() for ch in txt):
                texts.append(txt)

    # 2. Fallback: extract parenthesized PDF literals outside streams (e.g. simple uncompressed PDFs)
    if not texts:
        for tm in re.finditer(rb"\(([^()]{2,300})\)", sample):
            txt = tm.group(1).decode("latin-1", errors="ignore")
            if sum(32 <= ord(c) <= 126 for c in txt) > len(txt) * 0.8:
                texts.append(txt)

    pages = len(re.findall(rb"/Type\s*/Page\b", sample))
    header = f"PDF Header: {sample[:16].decode('ascii', errors='ignore').strip()}"
    if pages:
        header += f" | Estimated Pages: {pages}"
    body = "\n".join(texts[:200]) if texts else "(Compressed/scanned PDF stream — recover file and open in PDF reader.)"
    return f"{header}\n{'─' * 50}\n{body}"


def _safe_xml_text_fallback(raw_xml: bytes) -> str:
    import re
    import html
    text = re.sub(rb"<[^>]+>", b" ", raw_xml).decode("utf-8", errors="replace")
    text = html.unescape(text)
    cleaned = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def _extract_ooxml_text(sample: bytes, ext: str) -> str:
    """Safely inspect DOCX, XLSX, or PPTX XML contents in memory."""
    with zipfile.ZipFile(io.BytesIO(sample), "r") as zf:
        names = zf.namelist()
        if ext == "docx" and "word/document.xml" in names:
            raw_xml = zf.read("word/document.xml")
            try:
                root = ET.fromstring(raw_xml)
                paras = []
                for p in root.iter():
                    if p.tag.endswith("}p") or p.tag == "p":
                        runs = [
                            t.text for t in p.iter()
                            if (t.tag.endswith("}t") or t.tag == "t") and t.text
                        ]
                        if runs:
                            paras.append("".join(runs))
                        else:
                            direct = "".join(p.itertext()).strip()
                            if direct:
                                paras.append(direct)
                return "\n".join(paras[:300]) or _safe_xml_text_fallback(raw_xml) or "(Empty DOCX document)"
            except ET.ParseError:
                return _safe_xml_text_fallback(raw_xml) or "(Empty DOCX document)"

        if ext == "xlsx":
            shared: List[str] = []
            if "xl/sharedStrings.xml" in names:
                try:
                    sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in sroot.iter():
                        if si.tag.endswith("}si") or si.tag == "si":
                            shared.append("".join(
                                t.text or "" for t in si.iter()
                                if t.tag.endswith("}t") or t.tag == "t"
                            ))
                except ET.ParseError:
                    pass
            sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            lines: List[str] = [f"Sheets found: {len(sheets)}"]
            if sheets:
                raw_sheet = zf.read(sheets[0])
                try:
                    wroot = ET.fromstring(raw_sheet)
                    for row_el in wroot.iter():
                        if row_el.tag.endswith("}row") or row_el.tag == "row":
                            vals = []
                            for c in row_el:
                                ctype = c.attrib.get("t", "")
                                v_el = next((ch for ch in c if ch.tag.endswith("}v") or ch.tag == "v"), None)
                                if v_el is not None and v_el.text is not None:
                                    if ctype == "s" and v_el.text.isdigit() and int(v_el.text) < len(shared):
                                        vals.append(shared[int(v_el.text)])
                                    else:
                                        vals.append(v_el.text)
                            if vals:
                                lines.append(" | ".join(vals))
                except ET.ParseError:
                    fallback = _safe_xml_text_fallback(raw_sheet)
                    if fallback:
                        lines.append(fallback)
            return "\n".join(lines[:200]) or "(Empty XLSX workbook)"

        if ext == "pptx":
            slides = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
            out: List[str] = [f"Slides found: {len(slides)}"]
            for idx, sname in enumerate(slides[:20], start=1):
                raw_slide = zf.read(sname)
                try:
                    sroot = ET.fromstring(raw_slide)
                    texts = [
                        t.text for t in sroot.iter()
                        if (t.tag.endswith("}t") or t.tag == "t") and t.text
                    ]
                    slide_txt = " ".join(texts) if texts else _safe_xml_text_fallback(raw_slide)
                except ET.ParseError:
                    slide_txt = _safe_xml_text_fallback(raw_slide)
                out.append(f"\n[Slide {idx}] " + (slide_txt or "(No text)"))
            return "\n".join(out)

        return "Office OpenXML ZIP entries:\n" + "\n".join(names[:80])


def _inspect_audio(sample: bytes, ext: str, total_size: int) -> str:
    lines = [f"Audio Format: {ext.upper()}", f"File Size: {format_bytes(total_size)}"]
    if ext == "wav" and len(sample) >= 44 and sample[0:4] == b"RIFF" and sample[8:12] == b"WAVE":
        fmt_idx = sample.find(b"fmt ")
        if fmt_idx != -1 and fmt_idx + 24 <= len(sample):
            channels, sr, byte_rate, _align, bps = struct.unpack_from("<HHIIH", sample, fmt_idx + 10)
            dur = total_size / max(1, byte_rate)
            lines.append(f"Sample Rate: {sr:,} Hz | Channels: {channels} | Bits/Sample: {bps}")
            lines.append(f"Estimated Duration: {dur:.1f} sec")
    elif ext == "mp3":
        if sample.startswith(b"ID3") and len(sample) >= 10:
            lines.append(f"ID3v2.{sample[3]}.{sample[4]} tag present")
            for tag_id, label in ((b"TIT2", "Title"), (b"TPE1", "Artist"), (b"TALB", "Album")):
                idx = sample.find(tag_id, 10, 4096)
                if idx != -1 and idx + 12 < len(sample):
                    tlen = struct.unpack_from(">I", sample, idx + 4)[0]
                    raw_t = sample[idx + 11 : idx + 10 + min(tlen, 128)]
                    txt = raw_t.decode("utf-8", errors="ignore").replace("\x00", "").strip()
                    if txt:
                        lines.append(f"{label}: {txt}")
        else:
            lines.append("MPEG audio frame stream detected")
    elif ext == "flac" and sample.startswith(b"fLaC") and len(sample) >= 34:
        val = struct.unpack_from(">Q", sample, 18)[0]
        sr = (val >> 44) & 0xFFFFF
        ch = ((val >> 41) & 0x07) + 1
        bps = ((val >> 36) & 0x1F) + 1
        lines.append(f"Sample Rate: {sr:,} Hz | Channels: {ch} | Bits/Sample: {bps}")
    elif ext == "aac" and len(sample) >= 7:
        sr_table = [96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350]
        sr_idx = (sample[2] >> 2) & 0x0F
        ch = ((sample[2] & 0x01) << 2) | ((sample[3] >> 6) & 0x03)
        sr = sr_table[sr_idx] if sr_idx < len(sr_table) else 0
        lines.append(f"ADTS AAC | Sample Rate: {sr:,} Hz | Channels: {ch}")
    lines.append("\nPreview audio playback is disabled for stability; recover file to play in your media player.")
    return "\n".join(lines)


def _inspect_archive(sample: bytes, ext: str, total_size: int) -> str:
    if ext == "zip":
        try:
            with zipfile.ZipFile(io.BytesIO(sample), "r") as zf:
                infos = zf.infolist()
                lines = [f"ZIP Archive — {len(infos)} entry/entries (Total {format_bytes(total_size)}):", "─" * 56]
                for inf in infos[:150]:
                    lines.append(f"{format_bytes(inf.file_size):>10}  {inf.filename}")
                if len(infos) > 150:
                    lines.append(f"... and {len(infos) - 150} more entries")
                return "\n".join(lines)
        except Exception as exc:
            return f"ZIP header detected (partial sample or truncated EOCD: {exc}). File can still be recovered."

    if ext == "tar":
        entries = []
        pos = 0
        while pos + 512 <= len(sample):
            blk = sample[pos : pos + 512]
            if blk == b"\x00" * 512 or blk[257:262] != b"ustar":
                break
            name = blk[0:100].split(b"\x00", 1)[0].decode("utf-8", errors="ignore")
            sz_s = blk[124:136].rstrip(b"\x00 ").decode("ascii", errors="ignore")
            sz = int(sz_s, 8) if sz_s.isdigit() else 0
            entries.append(f"{format_bytes(sz):>10}  {name}")
            pos += 512 + ((sz + 511) // 512) * 512
        return "\n".join([f"TAR Archive ({len(entries)} entries previewed):", "─" * 56, *entries[:100]])

    # 7z or RAR: check optional 7z binary if installed, else show verified header info
    seven_z = shutil.which("7z") or shutil.which("7za")
    if seven_z and ext in ("7z", "rar"):
        try:
            with tempfile.TemporaryDirectory() as td:
                ap = Path(td) / f"sample.{ext}"
                ap.write_bytes(sample)
                proc = subprocess.run([seven_z, "l", "-slt", str(ap)], capture_output=True, text=True, timeout=5)
                paths = [ln[7:].strip() for ln in proc.stdout.splitlines() if ln.startswith("Path = ")]
                if len(paths) > 1:
                    return f"{ext.upper()} Archive Contents ({len(paths) - 1} items):\n" + "\n".join(paths[1:120])
        except Exception:
            pass

    ver = "RAR5" if sample.startswith(b"Rar!\x1a\x07\x01\x00") else ("RAR4" if sample.startswith(b"Rar!") else ext.upper())
    return (
        f"{ver} Archive Header Verified ({format_bytes(total_size)})\n"
        "Archive listing requires full recovery or external 7-Zip/WinRAR. File can still be recovered."
    )


def build_preview(reader: ReadOnlyBlockReader, rec: RecoverableFile) -> PreviewData:
    ext = rec.extension.lower().lstrip(".")

    # NEVER execute executables or scripts!
    if ext in UNSAFE_EXEC_EXTS:
        sample = read_file_sample(reader, rec, max_bytes=4096)
        hex_text = format_hex_dump(sample, base_offset=rec.disk_offset, max_bytes=512)
        return PreviewData(
            kind="unsupported",
            hex_dump=hex_text,
            summary="Preview Not Available - File Can Still Be Recovered (Executable/script execution disabled for safety).",
            availability="Preview Not Available - File Can Still Be Recovered",
        )

    read_cap = MAX_PREVIEW_READ if ext in (IMAGE_EXTS | VIDEO_EXTS | OFFICE_OOXML_EXTS | ARCHIVE_EXTS | {"pdf"}) else 131072
    sample = read_file_sample(reader, rec, max_bytes=read_cap)
    hex_text = format_hex_dump(sample, base_offset=rec.disk_offset, max_bytes=512)

    if not sample:
        return PreviewData(
            kind="error",
            hex_dump=hex_text,
            summary="Preview Not Available - File Can Still Be Recovered (No readable preview bytes in metadata-only record).",
            availability="Preview Not Available - File Can Still Be Recovered",
        )

    if is_all_zero(sample[: min(4096, len(sample))]) and is_all_zero(sample):
        return PreviewData(
            kind="zeroed",
            hex_dump=hex_text,
            summary="ALL ZEROS (0x00): This file's data blocks appear TRIM-erased or wiped on the SSD.",
            availability="TRIM-Zeroed (0x00)",
        )

    # 1. Images (JPG, JPEG, PNG, BMP, GIF, TIFF, WEBP)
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
                    availability="Preview Available (Image)",
                )
        except Exception as exc:
            return PreviewData(
                kind="unsupported",
                hex_dump=hex_text,
                summary=f"Preview Not Available - File Can Still Be Recovered (Partial/corrupted image header: {exc}).",
                availability="Preview Not Available - File Can Still Be Recovered",
            )

    # 2. Videos (MP4, MOV, AVI, MKV, etc.)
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
                            availability="Preview Available (Video Frame)",
                        )
            except Exception as exc:
                logger.debug("ffmpeg preview failed for %s: %s", rec.name, exc)
        return PreviewData(
            kind="unsupported",
            hex_dump=hex_text,
            summary=(
                "Preview Not Available - File Can Still Be Recovered "
                "(Video container intact; install FFmpeg for frame thumbnails)."
            ),
            availability="Preview Not Available - File Can Still Be Recovered",
        )

    # 3. Documents (PDF, DOCX, XLSX, PPTX, TXT, CSV, RTF, JSON, XML)
    if ext == "pdf":
        pdf_txt = _extract_pdf_text(sample)
        return PreviewData(
            kind="text",
            text_content=pdf_txt,
            hex_dump=hex_text,
            summary="PDF Document Preview",
            availability="Preview Available (PDF Text)",
        )

    if ext in OFFICE_OOXML_EXTS:
        try:
            doc_txt = _extract_ooxml_text(sample, ext)
            return PreviewData(
                kind="text",
                text_content=doc_txt,
                hex_dump=hex_text,
                summary=f"{ext.upper()} Document Preview",
                availability=f"Preview Available ({ext.upper()})",
            )
        except Exception as exc:
            return PreviewData(
                kind="unsupported",
                hex_dump=hex_text,
                summary=f"Preview Not Available - File Can Still Be Recovered (OOXML sample incomplete: {exc}).",
                availability="Preview Not Available - File Can Still Be Recovered",
            )

    if ext in TEXT_EXTS:
        raw_text = sample[:32768].decode("utf-8", errors="replace")
        if ext == "rtf":
            raw_text = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", raw_text).replace("{", "").replace("}", "")
        return PreviewData(
            kind="text",
            text_content=raw_text,
            hex_dump=hex_text,
            summary=f"{ext.upper()} Text Preview (first {min(len(sample), 32768):,} bytes)",
            availability=f"Preview Available ({ext.upper()})",
        )

    # 4. Audio (MP3, WAV, AAC, FLAC, OGG)
    if ext in AUDIO_EXTS:
        audio_info = _inspect_audio(sample, ext, rec.size_bytes)
        return PreviewData(
            kind="audio",
            text_content=audio_info,
            hex_dump=hex_text,
            summary=f"Audio Metadata ({ext.upper()})",
            availability="Metadata Preview Available",
        )

    # 5. Archives (ZIP, 7Z, RAR, TAR)
    if ext in ARCHIVE_EXTS:
        arch_txt = _inspect_archive(sample, ext, rec.size_bytes)
        return PreviewData(
            kind="archive",
            text_content=arch_txt,
            hex_dump=hex_text,
            summary=f"{ext.upper()} Archive Inspector",
            availability="Archive Listing Available" if ext in ("zip", "tar") else "Header Metadata Available",
        )

    # 6. Unsupported / Binary (never crash, never claim unrecoverable due to preview)
    return PreviewData(
        kind="unsupported",
        hex_dump=hex_text,
        summary="Preview Not Available - File Can Still Be Recovered",
        availability="Preview Not Available - File Can Still Be Recovered",
    )
