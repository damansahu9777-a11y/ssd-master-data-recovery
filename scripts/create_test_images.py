"""Builds realistic synthetic disk images simulating a deleted 256GB-style SSD partition."""

from __future__ import annotations

import io
import os
import struct
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Dict

from PIL import Image


def make_jpeg(color=(40, 140, 220), size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def make_png(color=(220, 90, 60), size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, (*color, 255)).save(buf, format="PNG")
    return buf.getvalue()


def make_bmp(color=(60, 200, 110), size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="BMP")
    return buf.getvalue()


def make_gif(color=(180, 120, 240), size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("P", size, 0).save(buf, format="GIF")
    return buf.getvalue()


def make_pdf(text: str = "SSD Recovery Test Document") -> bytes:
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        + f"3 0 obj << /Type /Page /Parent 2 0 R /Contents ({text}) >> endobj\n".encode("ascii")
        + b"xref\n0 4\n0000000000 65535 f \n"
        b"trailer << /Size 4 /Root 1 0 R >>\nstartxref\n180\n%%EOF\n"
    )


def make_ooxml(kind: str) -> bytes:
    """Create a valid minimal DOCX/XLSX/PPTX ZIP container."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types></Types>")
        if kind == "docx":
            zf.writestr("word/document.xml", "<w:document><w:body><w:p>Recovered DOCX</w:p></w:body></w:document>")
        elif kind == "xlsx":
            zf.writestr("xl/workbook.xml", "<workbook><sheets/></workbook>")
        elif kind == "pptx":
            zf.writestr("ppt/presentation.xml", "<p:presentation/>")
        else:
            zf.writestr("hello.txt", "Recovered ZIP Archive Payload!")
    return buf.getvalue()


def make_wav(duration_bytes: int = 2048) -> bytes:
    pcm = b"\x00\x01" * (duration_bytes // 2)
    return b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16) + b"data" + struct.pack("<I", len(pcm)) + pcm


def make_avi() -> bytes:
    payload = b"hdrl" + b"\x00" * 512 + b"movi" + b"\x11\x22" * 512
    return b"RIFF" + struct.pack("<I", 4 + len(payload)) + b"AVI " + payload


def make_mp4(brand: bytes = b"isom") -> bytes:
    ftyp = struct.pack(">I", 20) + b"ftyp" + brand + struct.pack(">I", 512) + brand
    moov = struct.pack(">I", 64) + b"moov" + (b"\x00" * 56)
    mdat = struct.pack(">I", 512) + b"mdat" + (b"\x5a" * 504)
    return ftyp + moov + mdat


def make_mkv() -> bytes:
    ebml_hdr = b"\x1a\x45\xdf\xa3" + b"\x84" + b"matr"
    # Segment element (ID 18 53 80 67) with VINT length 0x80 | 200 -> wait, use 2-byte vint 0x41 0x00 (256 bytes)
    seg_payload = b"\xaa" * 256
    seg = b"\x18\x53\x80\x67" + bytes([0x41, 0x00]) + seg_payload
    return ebml_hdr + seg


def make_mp3_id3() -> bytes:
    tag_body = b"TIT2" + b"\x00" * 28
    # Synchsafe length = 32
    id3 = b"ID3\x03\x00\x00\x00\x00\x00\x20" + tag_body
    # Valid MPEG1 Layer3 frame sync (0xFF 0xFB) repeated
    frames = (b"\xff\xfb\x90\x00" + b"\x44" * 413) * 4
    return id3 + frames


def make_rar4() -> bytes:
    return b"Rar!\x1a\x07\x00" + b"\xaa" * 128 + b"\xc4\x3d\x7b\x00\x40\x07\x00"


def make_7z() -> bytes:
    next_hdr_off = 256
    next_hdr_size = 32
    hdr = b"7z\xbc\xaf\x27\x1c\x00\x04\x00\x00\x00\x00" + struct.pack("<QQQ", next_hdr_off, next_hdr_size, 0)
    return hdr + (b"\x77" * next_hdr_off) + (b"\x88" * next_hdr_size)


def make_aac_adts() -> bytes:
    # 7-byte ADTS header with frame length 16 bytes -> total 5 frames
    frame_len = 16
    b3 = 0x00 | ((frame_len >> 11) & 0x03)
    b4 = (frame_len >> 3) & 0xFF
    b5 = ((frame_len & 0x07) << 5) | 0x1F
    hdr = bytes([0xFF, 0xF1, 0x50, b3, b4, b5, 0xFC])
    return (hdr + b"\x33" * (frame_len - 7)) * 6


def build_raw_carving_samples() -> Dict[str, bytes]:
    return {
        "photo.jpg": make_jpeg(),
        "screenshot.png": make_png(),
        "bitmap.bmp": make_bmp(),
        "anim.gif": make_gif(),
        "report.pdf": make_pdf("Important Financial Report"),
        "thesis.docx": make_ooxml("docx"),
        "budget.xlsx": make_ooxml("xlsx"),
        "deck.pptx": make_ooxml("pptx"),
        "archive.zip": make_ooxml("zip"),
        "backup.rar": make_rar4(),
        "bundle.7z": make_7z(),
        "clip.mp4": make_mp4(b"isom"),
        "movie.mov": make_mp4(b"qt  "),
        "legacy.avi": make_avi(),
        "series.mkv": make_mkv(),
        "song.mp3": make_mp3_id3(),
        "voice.wav": make_wav(),
        "stream.aac": make_aac_adts(),
    }


def _pack_usa_fixup(rec: bytearray, usn: bytes = b"\x01\x00", sector_size: int = 512) -> None:
    usa_off = 48
    usa_count = 1 + (len(rec) // sector_size)
    struct.pack_into("<HH", rec, 4, usa_off, usa_count)
    rec[usa_off : usa_off + 2] = usn
    for i in range(usa_count - 1):
        end_pos = (i + 1) * sector_size - 2
        orig = rec[end_pos : end_pos + 2]
        rec[usa_off + 2 + i * 2 : usa_off + 4 + i * 2] = orig
        rec[end_pos : end_pos + 2] = usn


def _make_mft_record(
    record_num: int,
    name: str,
    parent_rec: int,
    in_use: bool = True,
    is_dir: bool = False,
    resident_data: bytes | None = None,
    non_resident_lcn: int | None = None,
    non_resident_clusters: int = 0,
    real_size: int = 0,
    cluster_size: int = 4096,
) -> bytes:
    rec = bytearray(1024)
    rec[0:4] = b"FILE"
    flags = (0x01 if in_use else 0x00) | (0x02 if is_dir else 0x00)
    first_attr = 56
    struct.pack_into("<H", rec, 20, first_attr)
    struct.pack_into("<H", rec, 22, flags)
    struct.pack_into("<I", rec, 28, 1024)

    off = first_attr

    # $STANDARD_INFORMATION (0x10)
    si_val = bytearray(48)
    ft = 133500000000000000  # ~2024
    struct.pack_into("<QQQQ", si_val, 0, ft, ft, ft, ft)
    si_len = 24 + len(si_val)
    struct.pack_into("<IIBBBBHH", rec, off, 0x10, si_len, 0, 0, 0, 0, 0, 0)
    struct.pack_into("<IH", rec, off + 16, len(si_val), 24)
    rec[off + 24 : off + 24 + len(si_val)] = si_val
    off += si_len

    # $FILE_NAME (0x30)
    name_u16 = name.encode("utf-16le")
    fn_val = bytearray(66 + len(name_u16))
    struct.pack_into("<Q", fn_val, 0, parent_rec | (1 << 48))
    struct.pack_into("<QQQQ", fn_val, 8, ft, ft, ft, ft)
    struct.pack_into("<QQ", fn_val, 40, real_size, real_size)
    fn_val[64] = len(name)
    fn_val[65] = 1  # Win32 namespace
    fn_val[66:] = name_u16
    pad = (8 - ((24 + len(fn_val)) % 8)) % 8
    fn_attr_len = 24 + len(fn_val) + pad
    struct.pack_into("<IIBBBBHH", rec, off, 0x30, fn_attr_len, 0, 0, 0, 0, 0, 0)
    struct.pack_into("<IH", rec, off + 16, len(fn_val), 24)
    rec[off + 24 : off + 24 + len(fn_val)] = fn_val
    off += fn_attr_len

    # $DATA (0x80)
    if resident_data is not None:
        pad = (8 - ((24 + len(resident_data)) % 8)) % 8
        dlen = 24 + len(resident_data) + pad
        struct.pack_into("<IIBBBBHH", rec, off, 0x80, dlen, 0, 0, 0, 0, 0, 0)
        struct.pack_into("<IH", rec, off + 16, len(resident_data), 24)
        rec[off + 24 : off + 24 + len(resident_data)] = resident_data
        off += dlen
    elif non_resident_lcn is not None and non_resident_clusters > 0:
        # Encode single contiguous data run: header = (off_bytes<<4) | len_bytes
        len_b = non_resident_clusters.to_bytes(2, "little")
        off_b = non_resident_lcn.to_bytes(2, "little", signed=True)
        run = bytes([(len(off_b) << 4) | len(len_b)]) + len_b + off_b + b"\x00"
        pad = (8 - ((64 + len(run)) % 8)) % 8
        dlen = 64 + len(run) + pad
        struct.pack_into("<II", rec, off, 0x80, dlen)
        rec[off + 8] = 1  # non-resident
        struct.pack_into("<QQ", rec, off + 16, 0, non_resident_clusters - 1)
        struct.pack_into("<H", rec, off + 32, 64)  # data runs offset
        alloc_size = non_resident_clusters * cluster_size
        struct.pack_into("<QQQ", rec, off + 40, alloc_size, real_size, real_size)
        rec[off + 64 : off + 64 + len(run)] = run
        off += dlen

    # End marker
    struct.pack_into("<I", rec, off, 0xFFFFFFFF)
    _pack_usa_fixup(rec)
    return bytes(rec)


def build_deleted_ntfs_gpt_image(output_path: str | Path) -> Path:
    """Create a 16 MB GPT disk image with a DELETED NTFS partition (both active & deleted files,
    nested folders, a TRIM-zeroed file, backup NTFS boot sector, plus carved loose files!).
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sector_size = 512
    cluster_size = 4096
    disk_size = 16 * 1024 * 1024
    img = bytearray(disk_size)

    # Old NTFS partition starts at 1 MB (LBA 2048), size 12 MB
    part_start = 1 * 1024 * 1024
    part_size = 12 * 1024 * 1024
    total_secs = (part_size // sector_size) - 1
    mft_cluster = 4

    # Build NTFS boot sector
    boot = bytearray(512)
    boot[0:3] = b"\xeb\x52\x90"
    boot[3:11] = b"NTFS    "
    struct.pack_into("<H", boot, 0x0B, sector_size)
    struct.pack_into("<B", boot, 0x0D, cluster_size // sector_size)
    struct.pack_into("<H", boot, 0x0E, 0)  # reserved
    struct.pack_into("<Q", boot, 0x28, total_secs)
    struct.pack_into("<Q", boot, 0x30, mft_cluster)
    struct.pack_into("<b", boot, 0x40, -10)  # 2^10 = 1024 byte MFT record
    boot[510:512] = b"\x55\xaa"

    # Place primary AND backup NTFS boot sectors
    img[part_start : part_start + 512] = boot
    backup_off = part_start + total_secs * sector_size
    img[backup_off : backup_off + 512] = boot

    # Populate sample payloads in NTFS clusters
    jpg_data = make_jpeg((10, 200, 120))
    pdf_data = make_pdf("Lost Partition NTFS PDF")
    docx_data = make_ooxml("docx")

    mft_off = part_start + mft_cluster * cluster_size
    # Record 0 ($MFT covering 16 clusters = 64 KB = 64 records)
    img[mft_off : mft_off + 1024] = _make_mft_record(
        0, "$MFT", 5, in_use=True, non_resident_lcn=mft_cluster, non_resident_clusters=16, real_size=16 * cluster_size
    )
    # Record 3 ($Volume with label "MY_256GB_SSD")
    vol_rec = bytearray(_make_mft_record(3, "$Volume", 5, in_use=True))
    # Insert $VOLUME_NAME (0x60) before 0xFFFFFFFF
    end_pos = vol_rec.find(b"\xff\xff\xff\xff", 56)
    lbl_u16 = "MY_256GB_SSD".encode("utf-16le")
    vpad = (8 - ((24 + len(lbl_u16)) % 8)) % 8
    vlen = 24 + len(lbl_u16) + vpad
    if end_pos != -1 and end_pos + vlen + 4 < 1024:
        struct.pack_into("<IIBBBBHH", vol_rec, end_pos, 0x60, vlen, 0, 0, 0, 0, 0, 0)
        struct.pack_into("<IH", vol_rec, end_pos + 16, len(lbl_u16), 24)
        vol_rec[end_pos + 24 : end_pos + 24 + len(lbl_u16)] = lbl_u16
        struct.pack_into("<I", vol_rec, end_pos + vlen, 0xFFFFFFFF)
        # Re-fixup USA cleanly
        usa_off = struct.unpack_from("<H", vol_rec, 4)[0]
        vol_rec[510:512] = vol_rec[usa_off + 2 : usa_off + 4]
        vol_rec[1022:1024] = vol_rec[usa_off + 4 : usa_off + 6]
        _pack_usa_fixup(vol_rec)
    img[mft_off + 3 * 1024 : mft_off + 4 * 1024] = vol_rec

    # Record 5 (Root ".")
    img[mft_off + 5 * 1024 : mft_off + 6 * 1024] = _make_mft_record(5, ".", 5, in_use=True, is_dir=True)
    # Record 30: Folder "Photos"
    img[mft_off + 30 * 1024 : mft_off + 31 * 1024] = _make_mft_record(30, "Photos", 5, in_use=True, is_dir=True)
    # Record 31: Subfolder "2024_Trip" under Photos
    img[mft_off + 31 * 1024 : mft_off + 32 * 1024] = _make_mft_record(31, "2024_Trip", 30, in_use=True, is_dir=True)
    # Record 32: Folder "Documents"
    img[mft_off + 32 * 1024 : mft_off + 33 * 1024] = _make_mft_record(32, "Documents", 5, in_use=True, is_dir=True)

    # Record 33: Non-resident JPG in Photos/2024_Trip (cluster 40)
    jpg_lcn = 40
    jpg_clusters = (len(jpg_data) + cluster_size - 1) // cluster_size
    img[part_start + jpg_lcn * cluster_size : part_start + jpg_lcn * cluster_size + len(jpg_data)] = jpg_data
    img[mft_off + 33 * 1024 : mft_off + 34 * 1024] = _make_mft_record(
        33, "beach_sunset.jpg", 31, in_use=True, non_resident_lcn=jpg_lcn,
        non_resident_clusters=jpg_clusters, real_size=len(jpg_data),
    )

    # Record 34: DELETED non-resident DOCX in Documents (cluster 45)
    docx_lcn = 45
    docx_clusters = (len(docx_data) + cluster_size - 1) // cluster_size
    img[part_start + docx_lcn * cluster_size : part_start + docx_lcn * cluster_size + len(docx_data)] = docx_data
    img[mft_off + 34 * 1024 : mft_off + 35 * 1024] = _make_mft_record(
        34, "contract_deleted.docx", 32, in_use=False, non_resident_lcn=docx_lcn,
        non_resident_clusters=docx_clusters, real_size=len(docx_data),
    )

    # Record 35: Resident PDF note in Documents
    img[mft_off + 35 * 1024 : mft_off + 36 * 1024] = _make_mft_record(
        35, "small_note.txt", 32, in_use=True, resident_data=b"Hello from resident NTFS MFT attribute!", real_size=39
    )

    # Record 36: TRIM-ZEROED file (clusters 50..51 are all 0x00!)
    img[mft_off + 36 * 1024 : mft_off + 37 * 1024] = _make_mft_record(
        36, "trimmed_video.mp4", 5, in_use=False, non_resident_lcn=50,
        non_resident_clusters=2, real_size=8192,
    )

    # Also embed loose carved files in unallocated space (14 MB onward)
    unalloc = 14 * 1024 * 1024
    samples = build_raw_carving_samples()
    cursor = unalloc
    for fname, data in samples.items():
        if cursor + len(data) + 4096 >= disk_size:
            break
        img[cursor : cursor + len(data)] = data
        # Align next file on 4KB boundary with zero gap
        cursor = ((cursor + len(data) + 4095) // 4096) * 4096

    # Write Protective MBR + EMPTY Primary GPT (simulating user DELETING the partition in Disk Management!)
    img[446 + 4] = 0xEE
    struct.pack_into("<II", img, 446 + 8, 1, (disk_size // sector_size) - 1)
    img[510:512] = b"\x55\xaa"

    entries = bytearray(128 * 128)
    hdr = bytearray(92)
    hdr[0:8] = b"EFI PART"
    struct.pack_into("<III", hdr, 8, 0x00010000, 92, 0)
    struct.pack_into("<QQQQ", hdr, 24, 1, (disk_size // sector_size) - 1, 34, (disk_size // sector_size) - 34)
    struct.pack_into("<QIII", hdr, 72, 2, 128, 128, zlib.crc32(entries) & 0xFFFFFFFF)
    struct.pack_into("<I", hdr, 16, zlib.crc32(hdr) & 0xFFFFFFFF)
    img[sector_size : sector_size + 92] = hdr
    img[2 * sector_size : 2 * sector_size + len(entries)] = entries

    out.write_bytes(img)
    return out


def build_real_mkfs_images(out_dir: str | Path) -> Dict[str, Path]:
    """Use real system mkfs.ntfs / mkfs.vfat / mkfs.exfat to verify boot-sector & FS parsing."""
    base = Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    created: Dict[str, Path] = {}

    for fs_name, cmd_fn, size_mb in [
        ("ntfs", lambda p: ["mkfs.ntfs", "-F", "-f", "-L", "REAL_NTFS", str(p)], 8),
        ("fat32", lambda p: ["mkfs.vfat", "-F", "32", "-n", "REALFAT32", str(p)], 40),
        ("exfat", lambda p: ["mkfs.exfat", "-L", "REAL_EXFAT", str(p)], 8),
    ]:
        img_path = base / f"real_{fs_name}.img"
        with open(img_path, "wb") as fp:
            fp.truncate(size_mb * 1024 * 1024)
        proc = subprocess.run(cmd_fn(img_path), capture_output=True, text=True)
        if proc.returncode == 0:
            created[fs_name] = img_path
    return created


if __name__ == "__main__":
    target = Path("/home/antigravity/ssd_master_recovery/test_artifacts")
    p = build_deleted_ntfs_gpt_image(target / "deleted_ntfs_ssd.img")
    print("Created:", p, f"({p.stat().st_size:,} bytes)")
    mkfs = build_real_mkfs_images(target)
    for k, v in mkfs.items():
        print(f"Created real {k}:", v)
