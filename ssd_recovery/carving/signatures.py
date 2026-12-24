"""File signature database and container-aware size validators for RAW recovery."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from ..disk_io import ReadOnlyBlockReader


@dataclass(frozen=True)
class FileSignature:
    sig_id: int
    name: str
    extension: str
    category: str
    header: bytes
    max_size: int
    sector_aligned: bool = True
    header_offset: int = 0
    sub_check: Optional[Callable[[bytes], bool]] = None
    size_finder: Optional[Callable[[ReadOnlyBlockReader, int, int], Optional[Tuple[int, str, int]]]] = None
    # size_finder returns (exact_size_bytes, refined_ext, confidence_prob) or None


def _sub_riff_avi(hdr: bytes) -> bool:
    return len(hdr) >= 12 and hdr[0:4] == b"RIFF" and hdr[8:12] == b"AVI "


def _sub_riff_wav(hdr: bytes) -> bool:
    return len(hdr) >= 12 and hdr[0:4] == b"RIFF" and hdr[8:12] == b"WAVE"


def _sub_riff_webp(hdr: bytes) -> bool:
    return len(hdr) >= 12 and hdr[0:4] == b"RIFF" and hdr[8:12] == b"WEBP"


def _sub_jpeg(hdr: bytes) -> bool:
    return len(hdr) >= 4 and hdr[0:3] == b"\xff\xd8\xff" and hdr[3] in (0xE0, 0xE1, 0xE2, 0xE3, 0xDB, 0xEE, 0xC0, 0xC4, 0xFE)


def _sub_mp4_or_mov(hdr: bytes) -> bool:
    if len(hdr) < 12 or hdr[4:8] != b"ftyp":
        return False
    box_size = struct.unpack_from(">I", hdr, 0)[0]
    if box_size < 16 or box_size > 256:
        return False
    brand = hdr[8:12]
    known_brands = {
        b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42",
        b"avc1", b"M4V ", b"M4A ", b"qt  ", b"3gp4", b"3gp5", b"3gp6", b"heic", b"mif1",
        b"crx ", b"CRX ", b"dash", b"MSNV", b"f4v ",
    }
    return brand in known_brands


def _sub_mp3_id3(hdr: bytes) -> bool:
    if len(hdr) < 10 or hdr[0:3] != b"ID3":
        return False
    ver = hdr[3]
    if ver not in (2, 3, 4):
        return False
    # Synchsafe size bytes must have MSB 0
    return all((b & 0x80) == 0 for b in hdr[6:10])


def _sub_aac_adts(hdr: bytes) -> bool:
    if len(hdr) < 7:
        return False
    if hdr[0] != 0xFF or (hdr[1] & 0xF6) != 0xF0:
        return False
    frame_len = ((hdr[3] & 0x03) << 11) | (hdr[4] << 3) | ((hdr[5] & 0xE0) >> 5)
    return 7 <= frame_len <= 8192


def _sub_tiff_or_raw(hdr: bytes) -> bool:
    if len(hdr) < 12:
        return False
    if hdr[0:4] not in (b"II*\x00", b"MM\x00*"):
        return False
    endian = "<" if hdr[0:2] == b"II" else ">"
    ifd_off = struct.unpack_from(endian + "I", hdr, 4)[0]
    return 8 <= ifd_off <= 16 * 1024 * 1024


def _sub_bmp(hdr: bytes) -> bool:
    if len(hdr) < 18 or hdr[0:2] != b"BM":
        return False
    fsize = struct.unpack_from("<I", hdr, 2)[0]
    reserved = struct.unpack_from("<I", hdr, 6)[0]
    data_off = struct.unpack_from("<I", hdr, 10)[0]
    return reserved == 0 and 54 <= data_off < fsize <= 256 * 1024 * 1024


def _sub_zip(hdr: bytes) -> bool:
    if len(hdr) < 30 or hdr[0:4] != b"PK\x03\x04":
        return False
    fn_len = struct.unpack_from("<H", hdr, 26)[0]
    return 1 <= fn_len <= 1024


# ---------------- Container-aware exact size finders ----------------

def _find_riff_size(ext: str):
    def _finder(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
        hdr = reader.read_at(offset, 12)
        if len(hdr) < 12:
            return None
        payload = struct.unpack_from("<I", hdr, 4)[0]
        total = payload + 8
        if total < 16 or total > max_size:
            return None
        if reader.size_bytes > 0 and offset + total > reader.size_bytes:
            return None
        return total, ext, 88
    return _finder


def _find_bmp_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    hdr = reader.read_at(offset, 14)
    if len(hdr) < 14:
        return None
    fsize = struct.unpack_from("<I", hdr, 2)[0]
    if 54 <= fsize <= max_size and offset + fsize <= reader.size_bytes:
        return fsize, "bmp", 86
    return None


def _find_jpeg_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Find JPEG end-of-image marker FF D9 after scanning markers safely."""
    limit = min(max_size, reader.size_bytes - offset, 32 * 1024 * 1024)
    chunk_size = 128 * 1024
    pos = 2
    in_scan = False
    while pos < limit:
        buf = reader.read_at(offset + pos, min(chunk_size, limit - pos))
        if not buf:
            break
        if not in_scan:
            idx = 0
            while idx + 4 <= len(buf):
                if buf[idx] != 0xFF:
                    idx += 1
                    continue
                marker = buf[idx + 1]
                if marker == 0xD9:
                    return pos + idx + 2, "jpg", 86
                if marker == 0xDA:  # Start of Scan (entropy data follows until FF D9)
                    in_scan = True
                    pos += idx + 2
                    break
                if marker in (0x00, 0xFF) or (0xD0 <= marker <= 0xD8):
                    idx += 2
                    continue
                seg_len = struct.unpack_from(">H", buf, idx + 2)[0]
                if seg_len < 2:
                    return None
                idx += 2 + seg_len
            else:
                pos += max(1, len(buf) - 4)
            continue
        else:
            # Inside entropy-coded scan stream: find FF D9
            eoi = buf.find(b"\xff\xd9")
            if eoi != -1:
                total = pos + eoi + 2
                if total >= 128:
                    return total, "jpg", 84
            pos += max(1, len(buf) - 2)
    return None


def _find_png_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Walk PNG chunks to exact IEND end boundary."""
    limit = min(max_size, reader.size_bytes - offset, 64 * 1024 * 1024)
    pos = 8
    while pos + 12 <= limit:
        hdr = reader.read_at(offset + pos, 8)
        if len(hdr) < 8:
            return None
        chunk_len = struct.unpack_from(">I", hdr, 0)[0]
        ctype = hdr[4:8]
        if chunk_len > limit:
            return None
        if not all(32 <= b <= 126 for b in ctype):
            return None
        pos += 12 + chunk_len
        if ctype == b"IEND":
            return pos, "png", 92
    return None


def _find_gif_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    limit = min(max_size, reader.size_bytes - offset, 20 * 1024 * 1024)
    pos = 6
    while pos < limit:
        buf = reader.read_at(offset + pos, min(65536, limit - pos))
        if not buf:
            break
        idx = buf.find(b"\x00;")
        if idx != -1:
            return pos + idx + 2, "gif", 75
        pos += max(1, len(buf) - 2)
    return None


def _find_pdf_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Scan for the last %%EOF marker belonging to this PDF."""
    limit = min(max_size, reader.size_bytes - offset, 64 * 1024 * 1024)
    chunk_size = 128 * 1024
    pos = 0
    last_eof: Optional[int] = None
    while pos < limit:
        buf = reader.read_at(offset + pos, min(chunk_size, limit - pos))
        if not buf:
            break
        # Stop if another file header starts right after an EOF
        search_from = 0
        while True:
            idx = buf.find(b"%%EOF", search_from)
            if idx == -1:
                break
            end = pos + idx + 5
            # Include trailing CR/LF
            tail = buf[idx + 5 : idx + 7]
            for ch in tail:
                if ch in (10, 13):
                    end += 1
                else:
                    break
            last_eof = end
            # Check if bytes right after EOF look zero-padded (very strong boundary!)
            pad_start = idx + 5
            pad_slice = buf[pad_start : pad_start + 64]
            if len(pad_slice) >= 32 and pad_slice.count(0) > len(pad_slice) * 0.8:
                return last_eof, "pdf", 88
            search_from = idx + 5
        # Guard: if we already saw %%EOF and hit a big block of zeros, stop
        if last_eof is not None and buf.count(0) > len(buf) * 0.7:
            return last_eof, "pdf", 84
        # Guard: if we encounter a fresh %PDF- after already seeing %%EOF, stop at previous EOF
        if last_eof is not None and b"%PDF-" in buf[16:]:
            return last_eof, "pdf", 82
        pos += max(1, len(buf) - 16)
    if last_eof is not None:
        return last_eof, "pdf", 78
    return None


def _find_iso_bmff_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Walk MP4/MOV/M4A/HEIC ISO BMFF top-level boxes for EXACT file length."""
    limit = min(max_size, reader.size_bytes - offset)
    pos = 0
    brand = reader.read_at(offset + 8, 4)
    if brand == b"qt  ":
        ext = "mov"
    elif brand == b"M4A ":
        ext = "m4a"
    elif brand in (b"heic", b"mif1"):
        ext = "heic"
    elif brand in (b"crx ", b"CRX "):
        ext = "cr3"
    elif brand.startswith(b"3gp") or brand.startswith(b"3g2"):
        ext = "3gp"
    elif brand == b"M4V ":
        ext = "m4v"
    else:
        ext = "mp4"

    valid_atoms = {
        b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta",
        b"pnot", b"moof", b"mfra", b"pdin", b"styp", b"sidx", b"prft", b"udta",
    }
    saw_moov_or_mdat = False
    atom_count = 0
    while pos + 8 <= limit and atom_count < 1024:
        hdr = reader.read_at(offset + pos, 16)
        if len(hdr) < 8:
            break
        box_size = struct.unpack_from(">I", hdr, 0)[0]
        box_type = hdr[4:8]
        if box_type not in valid_atoms:
            break
        if box_size == 1:
            if len(hdr) < 16:
                break
            box_size = struct.unpack_from(">Q", hdr, 8)[0]
        elif box_size == 0:
            break
        if box_size < 8 or pos + box_size > limit:
            break
        if box_type in (b"moov", b"mdat"):
            saw_moov_or_mdat = True
        pos += box_size
        atom_count += 1

    if saw_moov_or_mdat and pos >= 32:
        return pos, ext, 90
    return None


def _find_zip_or_ooxml_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Find exact ZIP end via EOCD (PK\\x05\\x06) and detect DOCX/XLSX/PPTX inside!"""
    limit = min(max_size, reader.size_bytes - offset, 256 * 1024 * 1024)
    chunk_size = 128 * 1024
    pos = 0
    # Peek first 4KB for OOXML clues
    head = reader.read_at(offset, min(16384, limit))
    ext = "zip"
    if b"word/" in head:
        ext = "docx"
    elif b"xl/" in head:
        ext = "xlsx"
    elif b"ppt/" in head:
        ext = "pptx"

    while pos < limit:
        buf = reader.read_at(offset + pos, min(chunk_size, limit - pos))
        if not buf:
            break
        if ext == "zip":
            if b"word/document.xml" in buf or b"word/_rels" in buf:
                ext = "docx"
            elif b"xl/workbook.xml" in buf or b"xl/worksheets" in buf:
                ext = "xlsx"
            elif b"ppt/presentation.xml" in buf or b"ppt/slides" in buf:
                ext = "pptx"
        idx = buf.find(b"PK\x05\x06")
        if idx != -1 and idx + 22 <= len(buf):
            comment_len = struct.unpack_from("<H", buf, idx + 20)[0]
            cd_size = struct.unpack_from("<I", buf, idx + 12)[0]
            cd_off = struct.unpack_from("<I", buf, idx + 16)[0]
            total = pos + idx + 22 + comment_len
            # Sanity check: EOCD offset roughly matches cd_off + cd_size
            if cd_off + cd_size <= total and total >= 22:
                return total, ext, 90
        pos += max(1, len(buf) - 64)
    return None


def _find_ole2_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Estimate OLE2 (.doc/.xls/.ppt) size from FAT sector header and inspect stream names."""
    hdr = reader.read_at(offset, 512)
    if len(hdr) < 512:
        return None
    sec_shift = struct.unpack_from("<H", hdr, 30)[0]
    if not (9 <= sec_shift <= 12):
        return None
    sec_size = 1 << sec_shift
    num_fat_secs = struct.unpack_from("<I", hdr, 44)[0]
    max_sane = min(max_size, reader.size_bytes - offset, 64 * 1024 * 1024)
    # Inspect directory / stream data up to 1MB to identify DOC vs XLS vs PPT
    probe = reader.read_at(offset, min(512 * 1024, max_sane))
    ext = "doc"
    if "WordDocument".encode("utf-16le") in probe:
        ext = "doc"
    elif "Workbook".encode("utf-16le") in probe or "Book".encode("utf-16le") in probe:
        ext = "xls"
    elif "PowerPoint Document".encode("utf-16le") in probe:
        ext = "ppt"
    # Walk last used sector via FAT entries (simplified safe bound)
    est = min(max_sane, max(sec_size * 4, (num_fat_secs * (sec_size // 4)) * sec_size))
    # Trim trailing zero sectors within a conservative window
    if est > 256 * 1024:
        est = min(est, 256 * 1024)
    if num_fat_secs >= 1:
        difat0 = struct.unpack_from("<I", hdr, 76)[0]
        fat_off = offset + (difat0 + 1) * sec_size
        fat_sec = reader.read_at(fat_off, sec_size)
        if len(fat_sec) >= sec_size:
            last_used = 0
            for i in range(sec_size // 4):
                val = struct.unpack_from("<I", fat_sec, i * 4)[0]
                if val != 0xFFFFFFFF:
                    last_used = i + 1
            if last_used > 0:
                est = min(max_sane, (last_used + 1) * sec_size)
    return est, ext, 76


def _find_7z_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Exact 7z file size from its 32-byte signature header."""
    hdr = reader.read_at(offset, 32)
    if len(hdr) < 32:
        return None
    next_hdr_off = struct.unpack_from("<Q", hdr, 12)[0]
    next_hdr_size = struct.unpack_from("<Q", hdr, 20)[0]
    total = 32 + next_hdr_off + next_hdr_size
    if 32 <= total <= max_size and offset + total <= reader.size_bytes:
        return total, "7z", 94
    return None


def _find_rar_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    limit = min(max_size, reader.size_bytes - offset, 256 * 1024 * 1024)
    hdr = reader.read_at(offset, 8)
    is_v5 = hdr.startswith(b"Rar!\x1a\x07\x01\x00")
    pos = 0
    chunk_size = 128 * 1024
    while pos < limit:
        buf = reader.read_at(offset + pos, min(chunk_size, limit - pos))
        if not buf:
            break
        if not is_v5:
            # RAR4 end-of-archive block signature: C4 3D 7B 00 40 07 00
            idx = buf.find(b"\xc4\x3d\x7b\x00\x40\x07\x00")
            if idx != -1:
                return pos + idx + 7, "rar", 86
        else:
            # Stop at zero padding if we can't parse every v5 vint block
            if pos > 0 and buf.count(0) > len(buf) * 0.9:
                trimmed = len(buf.rstrip(b"\x00"))
                return pos + trimmed, "rar", 72
        pos += max(1, len(buf) - 16)
    return min(limit, 512 * 1024), "rar", 60


def _find_mkv_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Estimate MKV/WebM size by locating EBML Segment element length."""
    hdr = reader.read_at(offset, 128)
    if len(hdr) < 24:
        return None
    seg_idx = hdr.find(b"\x18\x53\x80\x67")  # Matroska Segment ID
    if seg_idx == -1:
        return None
    vint_pos = seg_idx + 4
    if vint_pos >= len(hdr):
        return None
    first = hdr[vint_pos]
    width = 0
    mask = 0x80
    for i in range(1, 9):
        if first & mask:
            width = i
            break
        mask >>= 1
    if width == 0 or vint_pos + width > len(hdr):
        return None
    val = first & (mask - 1)
    for j in range(1, width):
        val = (val << 8) | hdr[vint_pos + j]
    total = vint_pos + width + val
    if 64 <= total <= max_size and offset + total <= reader.size_bytes:
        ext = "webm" if b"webm" in hdr else "mkv"
        return total, ext, 88
    return None


def _find_mp3_id3_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Compute ID3v2 tag size + contiguous MPEG audio stream up to zero padding."""
    hdr = reader.read_at(offset, 10)
    if len(hdr) < 10:
        return None
    tag_size = (
        ((hdr[6] & 0x7F) << 21)
        | ((hdr[7] & 0x7F) << 14)
        | ((hdr[8] & 0x7F) << 7)
        | (hdr[9] & 0x7F)
    ) + 10
    pos = tag_size
    limit = min(max_size, reader.size_bytes - offset, 64 * 1024 * 1024)
    # Require MPEG sync word right after ID3 tag (or near it)
    sync_probe = reader.read_at(offset + pos, 64)
    if len(sync_probe) < 4:
        return None
    has_sync = any(sync_probe[i] == 0xFF and (sync_probe[i + 1] & 0xE0) == 0xE0 for i in range(len(sync_probe) - 1))
    if not has_sync:
        return None
    chunk_size = 64 * 1024
    while pos < limit:
        buf = reader.read_at(offset + pos, min(chunk_size, limit - pos))
        if not buf:
            break
        # Check for trailing run of zeros (sector padding at end of MP3)
        zero_run = buf.find(b"\x00" * 256)
        if zero_run != -1:
            end_bytes = buf[:zero_run].rstrip(b"\x00")
            return pos + len(end_bytes), "mp3", 78
        pos += len(buf)
    return pos, "mp3", 68


def _find_tiff_raw_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Identify TIFF vs CR2/NEF/DNG/ARW raw camera files and bound size conservatively."""
    hdr = reader.read_at(offset, 4096)
    if len(hdr) < 16:
        return None
    ext = "tiff"
    if len(hdr) >= 12 and hdr[8:10] == b"CR":
        ext = "cr2"
    elif b"DNGVersion" in hdr or b"\x12\xc6" in hdr:
        ext = "dng"
    elif b"NIKON" in hdr.upper():
        ext = "nef"
    elif b"SONY" in hdr.upper():
        ext = "arw"

    limit = min(max_size, reader.size_bytes - offset, 80 * 1024 * 1024)
    pos = 0
    chunk_size = 128 * 1024
    while pos < limit:
        buf = reader.read_at(offset + pos, min(chunk_size, limit - pos))
        if not buf:
            break
        z = buf.find(b"\x00" * 2048)
        if z != -1 and pos + z >= 4096:
            return pos + z, ext, 70
        pos += len(buf)
    return min(limit, 4 * 1024 * 1024), ext, 55


def _find_flac_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    limit = min(max_size, reader.size_bytes - offset, 128 * 1024 * 1024)
    pos = 4
    while pos < limit:
        buf = reader.read_at(offset + pos, min(65536, limit - pos))
        if not buf:
            break
        z = buf.find(b"\x00" * 512)
        if z != -1:
            return pos + z, "flac", 72
        pos += len(buf)
    return min(limit, 4 * 1024 * 1024), "flac", 60


def _find_aac_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Walk ADTS AAC frames for exact stream length."""
    limit = min(max_size, reader.size_bytes - offset, 32 * 1024 * 1024)
    pos = 0
    frames = 0
    while pos + 7 <= limit and frames < 200_000:
        hdr = reader.read_at(offset + pos, 7)
        if len(hdr) < 7 or hdr[0] != 0xFF or (hdr[1] & 0xF6) != 0xF0:
            break
        flen = ((hdr[3] & 0x03) << 11) | (hdr[4] << 3) | ((hdr[5] & 0xE0) >> 5)
        if flen < 7 or pos + flen > limit:
            break
        pos += flen
        frames += 1
    if frames >= 3:
        return pos, "aac", 82
    return None


def _find_asf_wmv_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Parse Microsoft ASF header object (WMV/WMA) to read exact File Properties file size."""
    hdr = reader.read_at(offset, 4096)
    if len(hdr) < 30:
        return None
    header_size = struct.unpack_from("<Q", hdr, 16)[0]
    # File Properties Object GUID: A1 DC AB 8C 47 A9 CF 11 8E E4 00 C0 0C 20 53 65
    fp_guid = bytes.fromhex("a1dcab8c47a9cf118ee400c00c205365")
    idx = hdr.find(fp_guid, 30)
    if idx != -1 and idx + 48 <= len(hdr):
        # File size sits at offset +40 inside File Properties Object
        file_size = struct.unpack_from("<Q", hdr, idx + 40)[0]
        if 32 <= file_size <= max_size and offset + file_size <= reader.size_bytes:
            ext = "wma" if (b"WMA" in hdr[: min(len(hdr), int(min(header_size, 4096)))] and b"WMV" not in hdr[: min(len(hdr), int(min(header_size, 4096)))]) else "wmv"
            return file_size, ext, 88
    return None


def _find_ogg_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Walk OGG pages conservatively until EOS flag (0x04) or end of contiguous stream."""
    limit = min(max_size, reader.size_bytes - offset, 64 * 1024 * 1024)
    pos = 0
    pages = 0
    while pos + 27 <= limit and pages < 100_000:
        hdr = reader.read_at(offset + pos, 27)
        if len(hdr) < 27 or hdr[0:4] != b"OggS":
            break
        hdr_type = hdr[5]
        num_segs = hdr[26]
        seg_table = reader.read_at(offset + pos + 27, num_segs)
        if len(seg_table) < num_segs:
            break
        body_len = sum(seg_table)
        pos += 27 + num_segs + body_len
        pages += 1
        if hdr_type & 0x04:  # End of logical bitstream
            return pos, "ogg", 86
    if pages >= 2:
        return pos, "ogg", 68
    return None


def _find_sqlite_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Exact SQLite 3 database size from page_size (offset 16) * page_count (offset 28)."""
    hdr = reader.read_at(offset, 100)
    if len(hdr) < 100 or hdr[0:16] != b"SQLite format 3\x00":
        return None
    raw_ps = struct.unpack_from(">H", hdr, 16)[0]
    page_size = 65536 if raw_ps == 1 else raw_ps
    if page_size < 512 or (page_size & (page_size - 1)) != 0:
        return None
    page_count = struct.unpack_from(">I", hdr, 28)[0]
    if page_count == 0:
        return None
    total = page_size * page_count
    if 512 <= total <= max_size and offset + total <= reader.size_bytes:
        return total, "sqlite", 94
    return None


def _find_pe_exe_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    """Validate Windows PE header (MZ -> PE\\0\\0) and compute exact raw image size from section table."""
    dos = reader.read_at(offset, 64)
    if len(dos) < 64 or dos[0:2] != b"MZ":
        return None
    pe_off = struct.unpack_from("<I", dos, 60)[0]
    if pe_off < 64 or pe_off > 4096 or offset + pe_off + 24 > reader.size_bytes:
        return None
    pe_hdr = reader.read_at(offset + pe_off, 512)
    if len(pe_hdr) < 24 or pe_hdr[0:4] != b"PE\x00\x00":
        return None
    num_sec = struct.unpack_from("<H", pe_hdr, 6)[0]
    opt_size = struct.unpack_from("<H", pe_hdr, 20)[0]
    chars = struct.unpack_from("<H", pe_hdr, 22)[0]
    if num_sec == 0 or num_sec > 96 or opt_size > 512:
        return None
    sec_start = pe_off + 24 + opt_size
    sec_table = reader.read_at(offset + sec_start, num_sec * 40)
    if len(sec_table) < num_sec * 40:
        return None
    max_end = sec_start + num_sec * 40
    for i in range(num_sec):
        raw_size = struct.unpack_from("<I", sec_table, i * 40 + 16)[0]
        raw_ptr = struct.unpack_from("<I", sec_table, i * 40 + 20)[0]
        if raw_ptr > 0 and raw_size > 0:
            max_end = max(max_end, raw_ptr + raw_size)
    if 512 <= max_end <= max_size and offset + max_end <= reader.size_bytes:
        ext = "dll" if (chars & 0x2000) else "exe"
        return max_end, ext, 86
    return None


def _find_rtf_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    limit = min(max_size, reader.size_bytes - offset, 16 * 1024 * 1024)
    pos = 0
    depth = 0
    while pos < limit:
        buf = reader.read_at(offset + pos, min(65536, limit - pos))
        if not buf:
            break
        for i, b in enumerate(buf):
            if b == ord("{"):
                depth += 1
            elif b == ord("}"):
                depth -= 1
                if depth <= 0 and pos + i >= 8:
                    return pos + i + 1, "rtf", 84
        pos += len(buf)
    return None


def _find_xml_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    limit = min(max_size, reader.size_bytes - offset, 8 * 1024 * 1024)
    buf = reader.read_at(offset, limit)
    if not buf:
        return None
    z = buf.find(b"\x00")
    end = z if z != -1 else len(buf)
    if end >= 16 and b">" in buf[:end]:
        return end, "xml", 72
    return None


def _find_gzip_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    hdr = reader.read_at(offset, 10)
    if len(hdr) < 10 or hdr[0:3] != b"\x1f\x8b\x08":
        return None
    limit = min(max_size, reader.size_bytes - offset, 64 * 1024 * 1024)
    pos = 10
    while pos < limit:
        buf = reader.read_at(offset + pos, min(65536, limit - pos))
        if not buf:
            break
        z = buf.find(b"\x00" * 512)
        if z != -1 and pos + z >= 16:
            return pos + z, "gz", 64
        pos += len(buf)
    return min(limit, 512 * 1024), "gz", 55


def _find_tar_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    hdr = reader.read_at(offset, 512)
    if len(hdr) < 512 or hdr[257:262] != b"ustar":
        return None
    limit = min(max_size, reader.size_bytes - offset, 128 * 1024 * 1024)
    pos = 0
    while pos + 512 <= limit:
        blk = reader.read_at(offset + pos, 512)
        if len(blk) < 512:
            break
        if blk == b"\x00" * 512:
            return pos + 512, "tar", 84
        if blk[257:262] != b"ustar":
            break
        size_oct = blk[124:136].rstrip(b"\x00 ").decode("ascii", errors="ignore")
        try:
            fsize = int(size_oct, 8) if size_oct else 0
        except ValueError:
            break
        pos += 512 + ((fsize + 511) // 512) * 512
    return (pos, "tar", 70) if pos >= 512 else None


def _find_mpeg_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    limit = min(max_size, reader.size_bytes - offset, 128 * 1024 * 1024)
    pos = 0
    while pos < limit:
        buf = reader.read_at(offset + pos, min(128 * 1024, limit - pos))
        if not buf:
            break
        idx = buf.find(b"\x00\x00\x01\xb9")  # MPEG Program End Code
        if idx != -1:
            return pos + idx + 4, "mpg", 80
        z = buf.find(b"\x00" * 2048)
        if z != -1 and pos + z >= 4096:
            return pos + z, "mpg", 62
        pos += max(1, len(buf) - 4)
    return None


def _sub_psd(hdr: bytes) -> bool:
    return len(hdr) >= 26 and hdr[0:4] == b"8BPS" and struct.unpack_from(">H", hdr, 4)[0] in (1, 2)


def _find_psd_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    hdr = reader.read_at(offset, 26)
    if not _sub_psd(hdr):
        return None
    limit = min(max_size, reader.size_bytes - offset, 128 * 1024 * 1024)
    pos = 26
    while pos < limit:
        buf = reader.read_at(offset + pos, min(65536, limit - pos))
        if not buf:
            break
        z = buf.find(b"\x00" * 2048)
        if z != -1 and pos + z >= 64:
            return pos + z, "psd", 74
        pos += len(buf)
    return min(limit, 1024 * 1024), "psd", 60


def _sub_pst(hdr: bytes) -> bool:
    if len(hdr) < 16 or hdr[0:4] != b"!BDN":
        return False
    # PST magic at +8 is b"SM" (0x53 0x4D) for Outlook PST/OST
    return hdr[8:10] == b"SM"


def _find_pst_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    hdr = reader.read_at(offset, 512)
    if len(hdr) < 256 or hdr[0:4] != b"!BDN" or hdr[8:10] != b"SM":
        return None
    ver = struct.unpack_from("<H", hdr, 10)[0]
    if ver >= 23:  # Unicode PST (64-bit file size at 0xB8)
        total = struct.unpack_from("<Q", hdr, 0xB8)[0]
    else:  # ANSI PST (32-bit file size at 0xA8)
        total = struct.unpack_from("<I", hdr, 0xA8)[0]
    if 512 <= total <= max_size and offset + total <= reader.size_bytes:
        return total, "pst", 90
    return None


def _sub_eml(hdr: bytes) -> bool:
    low = hdr.lower()
    return (b"from:" in low or b"subject:" in low or b"date:" in low) and (b"mime-version:" in low or b"return-path:" in low)


def _find_eml_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    limit = min(max_size, reader.size_bytes - offset, 16 * 1024 * 1024)
    head = reader.read_at(offset, min(4096, limit))
    if not _sub_eml(head):
        return None
    buf = reader.read_at(offset, min(limit, 512 * 1024))
    z = buf.find(b"\x00")
    end = z if z != -1 else len(buf)
    if end >= 32:
        return end, "eml", 82
    return None


def _sub_svg(hdr: bytes) -> bool:
    low = hdr.lower()
    return b"<svg" in low and (b"xmlns=" in low or b"viewbox=" in low)


def _find_svg_size(reader: ReadOnlyBlockReader, offset: int, max_size: int) -> Optional[Tuple[int, str, int]]:
    limit = min(max_size, reader.size_bytes - offset, 8 * 1024 * 1024)
    buf = reader.read_at(offset, limit)
    if not buf:
        return None
    idx = buf.lower().find(b"</svg>")
    if idx != -1:
        return idx + 6, "svg", 88
    return None


SIGNATURES: List[FileSignature] = [
    FileSignature(1, "JPEG Image", "jpg", "Images", b"\xff\xd8\xff", 32 * 1024 * 1024, sub_check=_sub_jpeg, size_finder=_find_jpeg_size),
    FileSignature(2, "PNG Image", "png", "Images", b"\x89PNG\r\n\x1a\n", 64 * 1024 * 1024, size_finder=_find_png_size),
    FileSignature(3, "GIF Image", "gif", "Images", b"GIF89a", 20 * 1024 * 1024, size_finder=_find_gif_size),
    FileSignature(4, "GIF Image", "gif", "Images", b"GIF87a", 20 * 1024 * 1024, size_finder=_find_gif_size),
    FileSignature(5, "BMP Image", "bmp", "Images", b"BM", 128 * 1024 * 1024, sub_check=_sub_bmp, size_finder=_find_bmp_size),
    FileSignature(6, "TIFF / RAW Photo (LE)", "tiff", "Images", b"II*\x00", 80 * 1024 * 1024, sub_check=_sub_tiff_or_raw, size_finder=_find_tiff_raw_size),
    FileSignature(7, "TIFF / RAW Photo (BE)", "tiff", "Images", b"MM\x00*", 80 * 1024 * 1024, sub_check=_sub_tiff_or_raw, size_finder=_find_tiff_raw_size),
    FileSignature(8, "WebP Image", "webp", "Images", b"RIFF", 32 * 1024 * 1024, sub_check=_sub_riff_webp, size_finder=_find_riff_size("webp")),
    FileSignature(9, "MP4 / MOV / 3GP Video", "mp4", "Videos", b"ftyp", 2 * 1024 * 1024 * 1024, header_offset=4, sub_check=_sub_mp4_or_mov, size_finder=_find_iso_bmff_size),
    FileSignature(10, "AVI Video", "avi", "Videos", b"RIFF", 2 * 1024 * 1024 * 1024, sub_check=_sub_riff_avi, size_finder=_find_riff_size("avi")),
    FileSignature(11, "MKV / WebM Video", "mkv", "Videos", b"\x1a\x45\xdf\xa3", 2 * 1024 * 1024 * 1024, size_finder=_find_mkv_size),
    FileSignature(12, "PDF Document", "pdf", "Documents", b"%PDF-1.", 128 * 1024 * 1024, size_finder=_find_pdf_size),
    FileSignature(13, "Office OLE2 (DOC/XLS/PPT)", "doc", "Documents", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", 128 * 1024 * 1024, size_finder=_find_ole2_size),
    FileSignature(14, "ZIP / OOXML (DOCX/XLSX/PPTX)", "zip", "Archives", b"PK\x03\x04", 256 * 1024 * 1024, sub_check=_sub_zip, size_finder=_find_zip_or_ooxml_size),
    FileSignature(15, "RAR Archive (v4)", "rar", "Archives", b"Rar!\x1a\x07\x00", 512 * 1024 * 1024, size_finder=_find_rar_size),
    FileSignature(16, "RAR Archive (v5)", "rar", "Archives", b"Rar!\x1a\x07\x01\x00", 512 * 1024 * 1024, size_finder=_find_rar_size),
    FileSignature(17, "7-Zip Archive", "7z", "Archives", b"7z\xbc\xaf\x27\x1c", 512 * 1024 * 1024, size_finder=_find_7z_size),
    FileSignature(18, "MP3 Audio (ID3)", "mp3", "Audio", b"ID3", 64 * 1024 * 1024, sub_check=_sub_mp3_id3, size_finder=_find_mp3_id3_size),
    FileSignature(19, "WAV Audio", "wav", "Audio", b"RIFF", 256 * 1024 * 1024, sub_check=_sub_riff_wav, size_finder=_find_riff_size("wav")),
    FileSignature(20, "FLAC Audio", "flac", "Audio", b"fLaC", 128 * 1024 * 1024, size_finder=_find_flac_size),
    FileSignature(21, "AAC Audio (ADTS)", "aac", "Audio", b"\xff\xf1", 32 * 1024 * 1024, sub_check=_sub_aac_adts, size_finder=_find_aac_size),
    FileSignature(22, "WMV / WMA (ASF)", "wmv", "Videos", bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"), 2 * 1024 * 1024 * 1024, size_finder=_find_asf_wmv_size),
    FileSignature(23, "OGG Audio / Video", "ogg", "Audio", b"OggS", 128 * 1024 * 1024, size_finder=_find_ogg_size),
    FileSignature(24, "SQLite 3 Database", "sqlite", "Databases", b"SQLite format 3\x00", 512 * 1024 * 1024, size_finder=_find_sqlite_size),
    FileSignature(25, "Windows Executable (PE)", "exe", "Executables", b"MZ", 128 * 1024 * 1024, size_finder=_find_pe_exe_size),
    FileSignature(26, "RTF Document", "rtf", "Documents", b"{\\rtf1", 32 * 1024 * 1024, size_finder=_find_rtf_size),
    FileSignature(27, "XML Document", "xml", "Other Files", b"<?xml ", 16 * 1024 * 1024, size_finder=_find_xml_size),
    FileSignature(28, "GZIP Archive", "gz", "Archives", b"\x1f\x8b\x08", 128 * 1024 * 1024, size_finder=_find_gzip_size),
    FileSignature(29, "TAR Archive", "tar", "Archives", b"ustar", 256 * 1024 * 1024, header_offset=257, size_finder=_find_tar_size),
    FileSignature(30, "MPEG Video", "mpg", "Videos", b"\x00\x00\x01\xba", 1024 * 1024 * 1024, size_finder=_find_mpeg_size),
    FileSignature(31, "Photoshop PSD", "psd", "Images", b"8BPS\x00", 512 * 1024 * 1024, sub_check=_sub_psd, size_finder=_find_psd_size),
    FileSignature(32, "Outlook PST/OST", "pst", "Emails", b"!BDN", 2 * 1024 * 1024 * 1024, sub_check=_sub_pst, size_finder=_find_pst_size),
    FileSignature(33, "Email Message (EML Return-Path)", "eml", "Emails", b"Return-Path:", 32 * 1024 * 1024, size_finder=_find_eml_size),
    FileSignature(34, "Email Message (EML MIME)", "eml", "Emails", b"MIME-Version:", 32 * 1024 * 1024, size_finder=_find_eml_size),
    FileSignature(35, "SVG Vector Image", "svg", "Images", b"<svg ", 16 * 1024 * 1024, size_finder=_find_svg_size),
]

SIG_BY_ID = {s.sig_id: s for s in SIGNATURES}
