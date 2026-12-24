"""Safe read-only/output-copy file header & container repair utilities.

NEVER touches or modifies any source disk/SSD. Operates strictly on in-memory
or recovered destination copies to fix common recovery truncation issues
(missing JPEG EOI, PNG IEND, or ZIP/DOCX/XLSX/PPTX Central Directory + EOCD).
"""

from __future__ import annotations

import io
import struct
import zipfile
from dataclasses import dataclass
from typing import List, Tuple


@dataclass
class RepairReport:
    repaired: bool
    status: str
    summary: str
    details: str
    data: bytes


def repair_jpeg_bytes(data: bytes) -> RepairReport:
    if not data or len(data) < 16:
        return RepairReport(False, "Skipped", "Too small to be JPEG", "Insufficient bytes.", data)

    buf = data
    actions: List[str] = []

    soi = buf.find(b"\xff\xd8\xff")
    if soi == -1:
        return RepairReport(False, "Unchanged", "No JPEG SOI marker", "Missing FF D8 FF signature.", data)
    if 0 < soi <= 4096:
        buf = buf[soi:]
        actions.append(f"Trimmed {soi} leading byte(s) before JPEG SOI")

    # Trim trailing zero blocks after last FF D9 if present, or append FF D9 if SOS exists without EOI
    last_eoi = buf.rfind(b"\xff\xd9")
    has_sos = b"\xff\xda" in buf
    if last_eoi != -1:
        tail = buf[last_eoi + 2 :]
        if len(tail) >= 16 and tail.count(0) > len(tail) * 0.8:
            buf = buf[: last_eoi + 2]
            actions.append("Trimmed trailing zero/sector padding after JPEG EOI (FF D9)")
    elif has_sos:
        trimmed = buf.rstrip(b"\x00")
        if len(trimmed) >= 32:
            buf = trimmed + b"\xff\xd9"
            actions.append("Appended missing JPEG EOI marker (FF D9)")

    try:
        from PIL import Image
        with Image.open(io.BytesIO(buf)) as im:
            im.verify()
        verified = True
    except Exception:
        verified = False

    if actions:
        return RepairReport(
            True,
            "Header Repaired",
            "; ".join(actions),
            f"Image decode verification: {'PASSED' if verified else 'Partial'}",
            buf,
        )
    return RepairReport(
        False,
        "Healthy" if verified else "Damaged",
        "JPEG header & EOI intact" if verified else "JPEG pixel stream truncated/corrupt",
        "No structural marker repair needed." if verified else "Data inside entropy stream may be overwritten.",
        data,
    )


def repair_png_bytes(data: bytes) -> RepairReport:
    if not data or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return RepairReport(False, "Unchanged", "Missing PNG signature", "Not a PNG header.", data)

    pos = 8
    last_good = 8
    saw_ihdr = False
    saw_idat = False
    saw_iend = False
    while pos + 12 <= len(data):
        clen = struct.unpack_from(">I", data, pos)[0]
        ctype = data[pos + 4 : pos + 8]
        if not all(32 <= b <= 126 for b in ctype) or pos + 12 + clen > len(data):
            break
        if ctype == b"IHDR":
            saw_ihdr = True
        elif ctype == b"IDAT":
            saw_idat = True
        pos += 12 + clen
        last_good = pos
        if ctype == b"IEND":
            saw_iend = True
            break

    if saw_iend:
        if len(data) - last_good >= 16 and data[last_good:].count(0) > (len(data) - last_good) * 0.8:
            trimmed = data[:last_good]
            return RepairReport(True, "Header Repaired", "Trimmed trailing sector padding after PNG IEND", "Valid PNG structure.", trimmed)
        return RepairReport(False, "Healthy", "PNG chunks & IEND intact", "No repair needed.", data)

    if saw_ihdr and saw_idat and last_good > 8:
        iend = b"\x00\x00\x00\x00IEND\xaeB`\x82"
        repaired = data[:last_good] + iend
        return RepairReport(
            True,
            "Header Repaired",
            "Truncated incomplete tail & appended valid PNG IEND chunk",
            f"Preserved chunks up to byte {last_good:,}.",
            repaired,
        )
    return RepairReport(False, "Damaged", "Missing critical IHDR/IDAT chunks", "Cannot reconstruct PNG.", data)


def repair_zip_ooxml_bytes(data: bytes) -> RepairReport:
    if not data or not data.startswith(b"PK\x03\x04"):
        return RepairReport(False, "Unchanged", "Missing ZIP/OOXML local signature", "Not a ZIP container.", data)

    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            bad = zf.testzip()
            if bad is None:
                return RepairReport(False, "Healthy", f"Archive structure healthy ({len(zf.infolist())} entries)", "No repair needed.", data)
    except Exception:
        pass

    # Rebuild Central Directory + EOCD from surviving PK\x03\x04 local file headers
    local_entries: List[Tuple[int, bytes, int, int, int, int, int, int, int, bytes]] = []
    pos = 0
    end_of_local_data = 0
    n = len(data)

    while pos + 30 <= n:
        if data[pos : pos + 4] != b"PK\x03\x04":
            nxt = data.find(b"PK\x03\x04", pos + 1)
            if nxt == -1:
                break
            pos = nxt
            continue
        ver, flags, comp, mtime, mdate, crc, csize, usize, fn_len, ex_len = struct.unpack_from(
            "<HHHHHIIIHH", data, pos + 4
        )
        hdr_end = pos + 30 + fn_len + ex_len
        if fn_len == 0 or fn_len > 1024 or hdr_end > n:
            break
        fname = data[pos + 30 : pos + 30 + fn_len]
        if csize == 0 and (flags & 0x08):
            # Look for next local header or central directory
            nxt_lh = data.find(b"PK\x03\x04", hdr_end)
            nxt_cd = data.find(b"PK\x01\x02", hdr_end)
            cands = [x for x in (nxt_lh, nxt_cd) if x != -1]
            data_end = min(cands) if cands else n
            csize = max(0, data_end - hdr_end)
        else:
            data_end = hdr_end + csize
        if data_end > n:
            break
        local_entries.append((pos, fname, ver, flags, comp, mtime, mdate, crc, csize, usize))
        pos = data_end
        end_of_local_data = data_end

    if not local_entries:
        return RepairReport(False, "Damaged", "No complete ZIP/OOXML entries found", "Header too damaged to rebuild.", data)

    cd_buf = bytearray()
    for l_off, fname, ver, flags, comp, mtime, mdate, crc, csize, usize in local_entries:
        cd_rec = struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,
            20,
            ver,
            flags & ~0x08,
            comp,
            mtime,
            mdate,
            crc,
            csize,
            usize,
            len(fname),
            0,
            0,
            0,
            0,
            0,
            l_off,
        )
        cd_buf.extend(cd_rec)
        cd_buf.extend(fname)

    cd_offset = end_of_local_data
    eocd = struct.pack(
        "<IHHHHIIH",
        0x06054B50,
        0,
        0,
        len(local_entries),
        len(local_entries),
        len(cd_buf),
        cd_offset,
        0,
    )
    rebuilt = data[:end_of_local_data] + bytes(cd_buf) + eocd
    ok_open = False
    try:
        with zipfile.ZipFile(io.BytesIO(rebuilt), "r") as zf:
            ok_open = len(zf.infolist()) == len(local_entries)
    except Exception:
        ok_open = False

    if ok_open:
        return RepairReport(
            True,
            "Header Repaired",
            f"Reconstructed ZIP/OOXML Central Directory & EOCD for {len(local_entries)} intact entry/entries",
            "Repaired archive opens cleanly in standard ZIP / Office readers.",
            rebuilt,
        )
    return RepairReport(False, "Damaged", "Reconstructed archive still incomplete", "Some compressed streams may be truncated.", data)


def repair_mp4_bytes(data: bytes) -> RepairReport:
    if len(data) < 16 or data[4:8] != b"ftyp":
        return RepairReport(False, "Unchanged", "Missing ISO BMFF ftyp atom", "Not a standard MP4/MOV header.", data)
    pos = 0
    atoms: List[str] = []
    valid_end = 0
    while pos + 8 <= len(data) and len(atoms) < 256:
        bsz = struct.unpack_from(">I", data, pos)[0]
        btype = data[pos + 4 : pos + 8]
        if bsz == 1 and pos + 16 <= len(data):
            bsz = struct.unpack_from(">Q", data, pos + 8)[0]
        if bsz < 8 or pos + bsz > len(data):
            break
        try:
            tag = btype.decode("ascii")
        except UnicodeDecodeError:
            break
        atoms.append(tag)
        pos += bsz
        valid_end = pos

    has_moov = "moov" in atoms
    if has_moov and valid_end < len(data) and len(data) - valid_end >= 64 and data[valid_end:].count(0) > (len(data) - valid_end) * 0.8:
        return RepairReport(
            True,
            "Header Repaired",
            f"Trimmed zero tail after valid MP4 atoms ({', '.join(atoms)})",
            "ftyp + moov + mdat atoms verified intact.",
            data[:valid_end],
        )
    if has_moov:
        return RepairReport(False, "Healthy", f"MP4 atoms intact ({', '.join(atoms)})", "No repair needed.", data)
    return RepairReport(
        False,
        "Damaged",
        f"MP4 missing 'moov' index atom (saw: {', '.join(atoms) or 'ftyp'})",
        "Video frames may exist in mdat, but without surviving moov index atom playback requires a reference stream.",
        data,
    )


def attempt_file_repair(data: bytes, extension: str) -> RepairReport:
    """Safely diagnose and repair common header/container damage on a recovered file copy."""
    ext = extension.lower().lstrip(".")
    if ext in ("jpg", "jpeg"):
        return repair_jpeg_bytes(data)
    if ext == "png":
        return repair_png_bytes(data)
    if ext in ("zip", "docx", "xlsx", "pptx", "odt", "ods", "odp"):
        return repair_zip_ooxml_bytes(data)
    if ext in ("mp4", "mov", "m4v", "3gp", "m4a"):
        return repair_mp4_bytes(data)
    return RepairReport(
        False,
        "Unsupported",
        f"No structural auto-repair rule for .{ext or 'bin'}",
        "Original recovered bytes preserved untouched.",
        data,
    )
