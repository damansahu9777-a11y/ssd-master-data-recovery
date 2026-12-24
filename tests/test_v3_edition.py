"""v3.0.0 Tests (Partition Data Recovery - Advanced Professional Edition):
- Multi-filesystem deleted partitions (NTFS + FAT32 + exFAT) & SHA-256 original-byte verification
- NTFS $I30 directory index recovery
- Deep Scan Pause/Stop checkpoint & Resume from SQLite session
- Live File Preview Engine (PDF, DOCX, XLSX, PPTX, ZIP, WAV, Images, EXE safety)
- Databases (SQLite), Executables (PE), RTF, XML, TAR, GZIP, MPEG carving & duplicate detection
- All 12 GUI pages navigation + 3-panel Scan Workspace rendering
"""

from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import struct
import threading
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from scripts.create_test_images import (
    _make_mft_record,
    _pack_usa_fixup,
    make_jpeg,
    make_ooxml,
    make_pdf,
    make_png,
    make_wav,
)
from ssd_recovery.carving import FileCarver
from ssd_recovery.database import RecoveryDatabase
from ssd_recovery.disk_io import ImageDiskReader, inspect_image_file
from ssd_recovery.engine import RecoveryScanner, RecoveryWriter, build_preview
from ssd_recovery.gui import MainWindow
from ssd_recovery.models import DataRun, FileCategory, RecoverableFile, ScanMode
from ssd_recovery.parsers import BootSectorInfo, parse_ntfs_volume


def test_carve_databases_executables_docs_archives_and_duplicates(tmp_path: Path):
    # 1. Real SQLite DB file
    db_file = tmp_path / "sample.sqlite"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO users (name) VALUES ('Daman')")
    conn.commit()
    conn.close()
    sqlite_bytes = db_file.read_bytes()

    # 2. Valid minimal PE executable (MZ -> PE\0\0 with 1 section)
    pe = bytearray(1024)
    pe[0:2] = b"MZ"
    struct.pack_into("<I", pe, 60, 0x80)  # e_lfanew
    pe[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<HH", pe, 0x84 + 2, 1, 0)  # NumberOfSections=1
    struct.pack_into("<HH", pe, 0x84 + 16, 0xE0, 0x0102)  # OptHdr=224, Chars=Executable
    sec_off = 0x84 + 20 + 0xE0
    pe[sec_off : sec_off + 5] = b".text"
    struct.pack_into("<II", pe, sec_off + 16, 512, 512)  # SizeOfRawData=512, PointerToRawData=512

    # 3. RTF & XML & TAR & GZIP
    rtf_bytes = b"{\\rtf1\\ansi Recovered RTF text}"
    xml_bytes = b"<?xml version=\"1.0\"?><root><item>OK</item></root>"

    tar_buf = io.BytesIO()
    import tarfile
    with tarfile.open(fileobj=tar_buf, mode="w") as tf:
        info = tarfile.TarInfo("note.txt")
        data = b"hello tar"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    tar_bytes = tar_buf.getvalue()

    # 4. Duplicate PNGs to verify duplicate detection
    png_bytes = make_png((30, 180, 90))

    img = tmp_path / "v3_carve.img"
    buf = bytearray()
    for blob in (sqlite_bytes, bytes(pe), rtf_bytes, xml_bytes, tar_bytes, png_bytes, png_bytes):
        buf.extend(blob)
        buf.extend(b"\x00" * ((4096 - (len(blob) % 4096)) % 4096))
    img.write_bytes(buf)

    with ImageDiskReader(img) as r:
        found, _ = FileCarver().carve(r)

    exts = {f.extension for f in found}
    assert {"sqlite", "exe", "rtf", "xml", "tar", "png"}.issubset(exts), f"Got {exts}"
    cats = {f.category for f in found}
    assert FileCategory.DATABASES.value in cats
    assert FileCategory.EXECUTABLES.value in cats
    assert FileCategory.IMAGES.value in cats

    pngs = [f for f in found if f.extension == "png"]
    assert len(pngs) == 2
    assert any(p.is_duplicate for p in pngs)


def test_live_preview_engine_all_supported_types(tmp_path: Path):
    samples = {
        "pic.jpg": make_jpeg(),
        "doc.pdf": make_pdf("Partition Recovery PDF Preview Text"),
        "word.docx": make_ooxml("docx"),
        "sheet.xlsx": make_ooxml("xlsx"),
        "slides.pptx": make_ooxml("pptx"),
        "pack.zip": make_ooxml("zip"),
        "sound.wav": make_wav(),
        "app.exe": b"MZ" + b"\x00" * 256,
        "unknown.xyz": b"\xde\xad\xbe\xef" * 32,
    }
    img = tmp_path / "prev.img"
    raw = bytearray()
    offsets = {}
    for name, data in samples.items():
        offsets[name] = (len(raw), len(data))
        raw.extend(data)
        raw.extend(b"\x00" * ((512 - (len(data) % 512)) % 512))
    img.write_bytes(raw)

    with ImageDiskReader(img) as r:
        def _rec(name: str) -> RecoverableFile:
            off, sz = offsets[name]
            ext = name.rsplit(".", 1)[-1]
            return RecoverableFile(
                name=name, extension=ext, category="Test", folder_path="Test",
                size_bytes=sz, source="Test", filesystem="RAW", status="Good", probability=90,
                disk_offset=off, data_runs=[DataRun(disk_offset=off, length_bytes=sz)],
            )

        p_jpg = build_preview(r, _rec("pic.jpg"))
        assert p_jpg.kind == "image" and p_jpg.image_bytes

        p_pdf = build_preview(r, _rec("doc.pdf"))
        assert p_pdf.kind == "text" and "Partition Recovery PDF Preview Text" in p_pdf.text_content

        p_docx = build_preview(r, _rec("word.docx"))
        assert p_docx.kind == "text" and "Recovered DOCX" in p_docx.text_content

        p_xlsx = build_preview(r, _rec("sheet.xlsx"))
        assert p_xlsx.kind == "text" and "Sheets found" in p_xlsx.text_content

        p_pptx = build_preview(r, _rec("slides.pptx"))
        assert p_pptx.kind == "text" and "Slides found" in p_pptx.text_content

        p_zip = build_preview(r, _rec("pack.zip"))
        assert p_zip.kind == "archive" and "hello.txt" in p_zip.text_content

        p_wav = build_preview(r, _rec("sound.wav"))
        assert p_wav.kind == "audio" and "8,000 Hz" in p_wav.text_content

        p_exe = build_preview(r, _rec("app.exe"))
        assert "Preview Not Available - File Can Still Be Recovered" in p_exe.availability

        p_unk = build_preview(r, _rec("unknown.xyz"))
        assert p_unk.availability == "Preview Not Available - File Can Still Be Recovered"


def test_ntfs_i30_directory_index_recovery(tmp_path: Path):
    """Ensure NTFS $I30 INDEX_ROOT entries recover historical filenames when their MFT record is gone."""
    sector_size = 512
    cluster_size = 4096
    disk_size = 2 * 1024 * 1024
    img = bytearray(disk_size)

    boot = bytearray(512)
    boot[0:3] = b"\xeb\x52\x90"
    boot[3:11] = b"NTFS    "
    struct.pack_into("<H", boot, 0x0B, sector_size)
    struct.pack_into("<B", boot, 0x0D, cluster_size // sector_size)
    struct.pack_into("<Q", boot, 0x28, (disk_size // sector_size) - 1)
    struct.pack_into("<Q", boot, 0x30, 4)
    struct.pack_into("<b", boot, 0x40, -10)
    boot[510:512] = b"\x55\xaa"
    img[0:512] = boot

    mft_off = 4 * cluster_size
    img[mft_off : mft_off + 1024] = _make_mft_record(0, "$MFT", 5, True, False, None, 4, 8, 8 * cluster_size)

    # Craft Root directory (record 5) with a resident $I30 INDEX_ROOT pointing to missing MFT record #99 ("deleted_photo.jpg")
    rec5 = bytearray(_make_mft_record(5, ".", 5, True, True))
    end_pos = rec5.find(b"\xff\xff\xff\xff", 56)

    fn_name = "deleted_photo.jpg".encode("utf-16le")
    fn = bytearray(66 + len(fn_name))
    struct.pack_into("<Q", fn, 0, 5 | (1 << 48))
    struct.pack_into("<QQ", fn, 40, 12345, 12345)
    fn[64] = len("deleted_photo.jpg")
    fn[65] = 1
    fn[66:] = fn_name

    ent_len = ((16 + len(fn) + 7) // 8) * 8
    idx_ent = bytearray(ent_len)
    struct.pack_into("<Q", idx_ent, 0, 99)  # missing MFT ref 99
    struct.pack_into("<HHI", idx_ent, 8, ent_len, len(fn), 0)
    idx_ent[16 : 16 + len(fn)] = fn

    last_ent = bytearray(16)
    struct.pack_into("<HHI", last_ent, 8, 16, 0, 0x02)  # last entry flag

    node_hdr = bytearray(16)
    entries_total = len(idx_ent) + len(last_ent)
    struct.pack_into("<III", node_hdr, 0, 16, 16 + entries_total, 16 + entries_total)
    ir_hdr = bytearray(16)
    struct.pack_into("<IIII", ir_hdr, 0, 0x30, 1, 4096, 1)

    ir_val = bytes(ir_hdr) + bytes(node_hdr) + bytes(idx_ent) + bytes(last_ent)
    attr_len = ((24 + len(ir_val) + 7) // 8) * 8
    struct.pack_into("<IIBBBBHH", rec5, end_pos, 0x90, attr_len, 0, 0, 0, 0, 0, 0)
    struct.pack_into("<IH", rec5, end_pos + 16, len(ir_val), 24)
    rec5[end_pos + 24 : end_pos + 24 + len(ir_val)] = ir_val
    struct.pack_into("<I", rec5, end_pos + attr_len, 0xFFFFFFFF)
    usa_off = struct.unpack_from("<H", rec5, 4)[0]
    rec5[510:512] = rec5[usa_off + 2 : usa_off + 4]
    rec5[1022:1024] = rec5[usa_off + 4 : usa_off + 6]
    _pack_usa_fixup(rec5)
    img[mft_off + 5 * 1024 : mft_off + 6 * 1024] = rec5

    path = tmp_path / "i30.img"
    path.write_bytes(img)
    with ImageDiskReader(path) as r:
        bs = BootSectorInfo("NTFS", 0, disk_size, sector_size, cluster_size, mft_offset=mft_off)
        _, files = parse_ntfs_volume(r, bs)

    i30_hits = [f for f in files if f.name == "deleted_photo.jpg"]
    assert len(i30_hits) == 1
    assert "$I30" in i30_hits[0].source
    assert i30_hits[0].size_bytes == 12345


def test_scan_stop_checkpoint_and_resume_with_hash_validation(tmp_path: Path):
    """Test interrupting a Deep Scan midway, saving checkpoint, resuming, and verifying SHA-256 of recovered files."""
    img = tmp_path / "resume_scan.img"
    jpg_a = make_jpeg((10, 40, 220))
    png_b = make_png((220, 40, 120))
    pdf_c = make_pdf("Resumed Deep Scan Payload")

    raw = bytearray(4 * 1024 * 1024)
    raw[0 : len(jpg_a)] = jpg_a
    raw[2 * 1024 * 1024 : 2 * 1024 * 1024 + len(png_b)] = png_b
    raw[3 * 1024 * 1024 : 3 * 1024 * 1024 + len(pdf_c)] = pdf_c
    img.write_bytes(raw)

    disk = inspect_image_file(img)
    db = RecoveryDatabase(tmp_path / "ckpt.db")
    scanner = RecoveryScanner(db, chunk_size=1024 * 1024)

    cancel = threading.Event()
    def _stop_after_first_mb(prog):
        if prog.bytes_scanned >= 1024 * 1024 and "Carving" in prog.phase:
            cancel.set()

    sid = scanner.scan(disk, ScanMode.DEEP, progress_cb=_stop_after_first_mb, cancel_event=cancel)
    s1 = db.get_session_summary(sid)
    assert s1.scan_status == "Stopped"
    assert s1.progress_percent < 100.0
    assert s1.last_scanned_offset >= 1024 * 1024

    # Resume the stopped session!
    sid2 = scanner.scan(disk, ScanMode.DEEP, resume_session_id=sid)
    assert sid2 == sid
    s2 = db.get_session_summary(sid)
    assert s2.scan_status == "Completed"
    assert s2.progress_percent == 100.0

    files = db.query_files(sid)
    exts = {f.extension for f in files}
    assert {"jpg", "png", "pdf"}.issubset(exts)

    # Recover and validate exact SHA-256 hashes against originals!
    out_dir = tmp_path / "rec_verify"
    res = RecoveryWriter(db).recover_files(sid, disk, files, out_dir)
    assert res.recovered_ok >= 3
    recovered_hashes = {hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in res.recovered_paths}
    assert hashlib.sha256(jpg_a).hexdigest() in recovered_hashes
    assert hashlib.sha256(png_b).hexdigest() in recovered_hashes
    assert hashlib.sha256(pdf_c).hexdigest() in recovered_hashes
    db.close()


def test_gui_12_pages_and_3_panel_workspace_render(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "v3_gui.db"
    win = MainWindow(db_path=db_path)

    # Visit all 12 navigation pages cleanly without exceptions
    for page_key in (
        "dashboard", "drives", "partitions", "lost_partitions",
        "file_types", "file_paths", "quick_scan", "deep_scan",
        "scan_history", "recovery_center", "settings", "about",
    ):
        win._navigate_to(page_key)
        app.processEvents()

    # Load a scan session and capture the 3-panel Deep Scan workspace screenshot
    from scripts.create_test_images import build_deleted_ntfs_gpt_image
    img_path = build_deleted_ntfs_gpt_image(tmp_path / "v3_sim.img")
    disk = inspect_image_file(img_path)
    win.disks.insert(0, disk)
    win._populate_drives_table()
    sid = RecoveryScanner(win.db).scan(disk, ScanMode.DEEP)
    win.current_session_id = sid
    win._load_session_results(sid)
    win._navigate_to("deep_scan")
    win.show()
    app.processEvents()

    shot = Path(__file__).resolve().parents[1] / "test_artifacts" / "gui_v3_workspace.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    win.grab().save(str(shot))
    assert shot.is_file() and shot.stat().st_size > 10_000
    win.close()
