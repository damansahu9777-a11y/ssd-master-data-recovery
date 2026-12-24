"""v4.0.0 Tests (EaseUS-Style Upgrade):
- Windows $Recycle.Bin ($I/$R v1 & v2) original path/name/date recovery & Recycle Bin bucket
- ScanMode.UNIFIED (Instant FS -> Lost Partitions -> Deep RAW Carving)
- Email (PST, EML), Photoshop PSD, SVG, and Canon CR3 RAW carving
- Safe Header/Container Repair (JPEG EOI, PNG IEND, truncated ZIP/DOCX Central Directory rebuild)
- EaseUS Dashboard drive cards, Path/Type tabs, Pill filters, Thumbnail Grid View & sticky bar
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from scripts.create_test_images import (
    _make_mft_record,
    _pack_usa_fixup,
    make_jpeg,
    make_ooxml,
    make_png,
)
from ssd_recovery.carving import FileCarver
from ssd_recovery.database import RecoveryDatabase
from ssd_recovery.disk_io import ImageDiskReader, inspect_image_file
from ssd_recovery.engine import RecoveryScanner, RecoveryWriter, attempt_file_repair
from ssd_recovery.gui import MainWindow
from ssd_recovery.models import FileCategory, RecoverySource, ScanMode


def test_recycle_bin_i_r_reconstruction_and_unified_scan(tmp_path: Path):
    """Ensure Windows $Recycle.Bin $I/$R metadata restores original names & folders via ScanMode.UNIFIED."""
    sec = 512
    csize = 4096
    disk_size = 4 * 1024 * 1024
    img = bytearray(disk_size)

    # Single NTFS partition at 0 with MBR entry
    part_off = 1 * 1024 * 1024
    part_len = disk_size - part_off
    boot = bytearray(512)
    boot[0:3] = b"\xeb\x52\x90"
    boot[3:11] = b"NTFS    "
    struct.pack_into("<H", boot, 0x0B, sec)
    struct.pack_into("<B", boot, 0x0D, csize // sec)
    struct.pack_into("<Q", boot, 0x28, (part_len // sec) - 1)
    struct.pack_into("<Q", boot, 0x30, 4)
    struct.pack_into("<b", boot, 0x40, -10)
    boot[510:512] = b"\x55\xaa"
    img[part_off : part_off + 512] = boot

    img[446 + 4] = 0x07
    struct.pack_into("<II", img, 446 + 8, part_off // sec, part_len // sec)
    img[510:512] = b"\x55\xaa"

    mft_off = part_off + 4 * csize
    img[mft_off : mft_off + 1024] = _make_mft_record(0, "$MFT", 5, True, False, None, 4, 16, 16 * csize)
    img[mft_off + 5 * 1024 : mft_off + 6 * 1024] = _make_mft_record(5, ".", 5, True, True)
    img[mft_off + 25 * 1024 : mft_off + 26 * 1024] = _make_mft_record(25, "$Recycle.Bin", 5, True, True)
    img[mft_off + 26 * 1024 : mft_off + 27 * 1024] = _make_mft_record(26, "S-1-5-21-999", 25, True, True)

    # Create Windows 10/11 $I (v2) + $R payload
    jpg_bytes = make_jpeg((15, 140, 240))
    orig_win_path = "C:\\Users\\Daman\\Pictures\\vacation_2026.jpg"
    path_u16 = orig_win_path.encode("utf-16le")
    i_v2 = struct.pack("<QQQI", 2, len(jpg_bytes), 134100000000000000, len(orig_win_path)) + path_u16
    img[part_off + 30 * csize : part_off + 30 * csize + len(jpg_bytes)] = jpg_bytes
    img[mft_off + 27 * 1024 : mft_off + 28 * 1024] = _make_mft_record(
        27, "$IABC123.jpg", 26, True, False, resident_data=i_v2
    )
    img[mft_off + 28 * 1024 : mft_off + 29 * 1024] = _make_mft_record(
        28, "$RABC123.jpg", 26, True, False, None, 30, 1, len(jpg_bytes)
    )

    # Windows 7/8 $I (v1) + $R resident payload
    doc_payload = b"%PDF-1.4 Test Tax Form\n%%EOF\n"
    orig_v1_path = "D:\\Tax\\2025_return.pdf"
    p_v1 = orig_v1_path.encode("utf-16le") + b"\x00\x00"
    i_v1 = struct.pack("<QQQ", 1, len(doc_payload), 133800000000000000) + p_v1.ljust(520, b"\x00")
    img[mft_off + 29 * 1024 : mft_off + 30 * 1024] = _make_mft_record(
        29, "$I777777.pdf", 26, True, False, resident_data=i_v1
    )
    img[mft_off + 30 * 1024 : mft_off + 31 * 1024] = _make_mft_record(
        30, "$R777777.pdf", 26, True, False, resident_data=doc_payload
    )

    img_path = tmp_path / "recycle_sim.img"
    img_path.write_bytes(img)
    disk = inspect_image_file(img_path)
    db = RecoveryDatabase(tmp_path / "rb.db")

    sid = RecoveryScanner(db).scan(disk, ScanMode.UNIFIED)
    rb_files = db.query_files(sid, bucket_filter="recycle_bin", hide_os_files=True)
    names = {f.name: f for f in rb_files}
    assert "vacation_2026.jpg" in names, f"Got: {list(names)}"
    assert "2025_return.pdf" in names, f"Got: {list(names)}"
    assert names["vacation_2026.jpg"].source == RecoverySource.RECYCLE_BIN.value
    assert "Users/Daman/Pictures" in names["vacation_2026.jpg"].folder_path
    assert names["vacation_2026.jpg"].modified_time != ""

    counts = db.get_bucket_counts(sid, hide_os_files=True)
    assert counts["recycle_bin"] >= 2

    # Recover and confirm byte-exact output
    out_dir = tmp_path / "rb_out"
    res = RecoveryWriter(db).recover_files(sid, disk, [names["vacation_2026.jpg"]], out_dir)
    assert res.recovered_ok == 1
    assert Path(res.recovered_paths[0]).read_bytes() == jpg_bytes
    db.close()


def test_email_psd_svg_cr3_carving(tmp_path: Path):
    """Verify carving for Outlook PST, EML mail, Photoshop PSD, SVG vector, and Canon CR3."""
    # 1. Outlook Unicode PST header
    pst = bytearray(1024)
    pst[0:4] = b"!BDN"
    pst[8:10] = b"SM"
    struct.pack_into("<H", pst, 10, 23)  # Unicode version >= 23
    struct.pack_into("<Q", pst, 0xB8, 1024)

    # 2. EML email
    eml = b"Return-Path: <sender@example.com>\r\nFrom: Alice <alice@example.com>\r\nSubject: Recovered SSD Receipt\r\nMIME-Version: 1.0\r\n\r\nBody text.\r\n"

    # 3. Photoshop PSD
    psd = bytearray(512)
    psd[0:6] = b"8BPS\x00\x01"
    psd[26:64] = b"\x01\x02\x03\x04" * 9

    # 4. SVG
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><circle cx="50" cy="50" r="40"/></svg>'

    # 5. Canon CR3 (ISO BMFF ftypcrx )
    ftyp = struct.pack(">I4s4sI", 20, b"ftyp", b"crx ", 0) + b"isom"
    moov = struct.pack(">I4s", 16, b"moov") + b"\x00" * 8
    cr3 = ftyp + moov

    buf = bytearray()
    for blob in (bytes(pst), eml, bytes(psd), svg, cr3):
        buf.extend(blob)
        buf.extend(b"\x00" * ((4096 - (len(blob) % 4096)) % 4096))
    img = tmp_path / "v4_carve.img"
    img.write_bytes(buf)

    with ImageDiskReader(img) as r:
        found, _ = FileCarver().carve(r)

    exts = {f.extension for f in found}
    assert {"pst", "eml", "psd", "svg", "cr3"}.issubset(exts), f"Got {exts}"
    cats = {f.category for f in found}
    assert FileCategory.EMAILS.value in cats
    assert FileCategory.IMAGES.value in cats


def test_header_repair_jpeg_png_and_docx_container(tmp_path: Path):
    """Test real in-memory/output repair of truncated JPEG EOI, missing PNG IEND, and truncated DOCX EOCD."""
    # 1. Truncated JPEG missing FF D9
    good_jpg = make_jpeg((190, 60, 40))
    eoi_pos = good_jpg.rfind(b"\xff\xd9")
    assert eoi_pos != -1
    broken_jpg = good_jpg[:eoi_pos] + b"\x00" * 128
    rep_jpg = attempt_file_repair(broken_jpg, "jpg")
    assert rep_jpg.repaired is True
    assert rep_jpg.data.endswith(b"\xff\xd9")
    with Image.open(io.BytesIO(rep_jpg.data)) as im:
        im.verify()

    # 2. Truncated PNG missing IEND
    good_png = make_png((30, 120, 210))
    iend_pos = good_png.rfind(b"\x00\x00\x00\x00IEND")
    assert iend_pos != -1
    broken_png = good_png[:iend_pos] + b"\xff\x00garbage"
    rep_png = attempt_file_repair(broken_png, "png")
    assert rep_png.repaired is True
    assert rep_png.data.endswith(b"IEND\xaeB`\x82")
    with Image.open(io.BytesIO(rep_png.data)) as im:
        im.verify()

    # 3. Corrupted DOCX missing Central Directory & EOCD!
    good_docx = make_ooxml("docx")
    cd_idx = good_docx.find(b"PK\x01\x02")
    assert cd_idx > 30
    broken_docx = good_docx[:cd_idx]  # Completely stripped Central Directory + EOCD!
    try:
        with zipfile.ZipFile(io.BytesIO(broken_docx), "r"):
            raise AssertionError("Expected BadZipFile on truncated DOCX")
    except zipfile.BadZipFile:
        pass

    rep_docx = attempt_file_repair(broken_docx, "docx")
    assert rep_docx.repaired is True
    with zipfile.ZipFile(io.BytesIO(rep_docx.data), "r") as zf:
        assert "word/document.xml" in zf.namelist()
        assert b"Recovered DOCX" in zf.read("word/document.xml")

    # End-to-end RecoveryWriter(..., attempt_repair=True) + source immutability check!
    raw_img = tmp_path / "broken_copy.img"
    raw_img.write_bytes(broken_docx + b"\x00" * (4096 - len(broken_docx) % 4096))
    src_hash_before = hashlib.sha256(raw_img.read_bytes()).hexdigest()

    disk = inspect_image_file(raw_img)
    db = RecoveryDatabase(tmp_path / "rep.db")
    sid = RecoveryScanner(db).scan(disk, ScanMode.QUICK)
    from ssd_recovery.models import DataRun, RecoverableFile
    rec = RecoverableFile(
        name="report_broken.docx", extension="docx", category="Documents",
        folder_path="Docs", size_bytes=len(broken_docx), source="Test",
        filesystem="RAW", status="Partial", probability=60,
        disk_offset=0, data_runs=[DataRun(disk_offset=0, length_bytes=len(broken_docx))],
    )
    out_dir = tmp_path / "repaired_out"
    res = RecoveryWriter(db).recover_files(sid, disk, [rec], out_dir, attempt_repair=True)
    assert res.recovered_ok == 1
    out_docx = Path(res.recovered_paths[0])
    with zipfile.ZipFile(out_docx, "r") as zf:
        assert "word/document.xml" in zf.namelist()
    assert hashlib.sha256(raw_img.read_bytes()).hexdigest() == src_hash_before
    db.close()


def test_easeus_dashboard_cards_buckets_gallery_and_filters(tmp_path: Path):
    """Render EaseUS Dashboard cards, 3-pane Path/Type tabs, Pill filters & Thumbnail Grid gallery."""
    app = QApplication.instance() or QApplication([])
    from scripts.create_test_images import build_deleted_ntfs_gpt_image

    img_path = build_deleted_ntfs_gpt_image(tmp_path / "v4_sim.img")
    disk = inspect_image_file(img_path)

    win = MainWindow(db_path=tmp_path / "v4_gui.db")
    win.disks.insert(0, disk)
    win._populate_drives_table()
    assert win.dash_drives_layout.count() >= 1

    win.show()
    app.processEvents()
    art_dir = Path(__file__).resolve().parents[1] / "test_artifacts"
    art_dir.mkdir(parents=True, exist_ok=True)
    dash_shot = art_dir / "gui_v4_dashboard.png"
    win.grab().save(str(dash_shot))
    assert dash_shot.is_file() and dash_shot.stat().st_size > 10_000

    sid = RecoveryScanner(win.db).scan(disk, ScanMode.UNIFIED)
    win.current_session_id = sid
    win._load_session_results(sid)
    win._navigate_to("deep_scan")

    # Test pill / bucket filter, size filter, check visible & sticky bar sync
    win._set_bucket_filter("raw_carved")
    assert len(win.current_files) > 0
    win._set_bucket_filter("all")
    win._bulk_check_visible(True)
    assert "Selected:" in win.sticky_sel_lbl.text()

    # Switch to Thumbnail Grid View and capture screenshot
    win._set_view_mode("grid")
    app.processEvents()
    # Allow ThumbBatchWorker to generate thumbnails cleanly
    if win.thumb_worker and win.thumb_worker.isRunning():
        win.thumb_worker.wait(2500)
    app.processEvents()

    gal_shot = art_dir / "gui_v4_gallery.png"
    win.grab().save(str(gal_shot))
    assert gal_shot.is_file() and gal_shot.stat().st_size > 10_000
    assert win.thumb_grid.count() > 0
    win.close()
