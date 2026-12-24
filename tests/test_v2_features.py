"""v2.0.0 Tests: Repartitioned 256GB-style SSD scenario (old personal data vs Windows OS noise
+ new D: NTFS overlay), resumable SHA-256 disk imaging, TRIM diagnostics, WMV/3GP/OGG carving,
Dark/Light theme toggle, and persistent settings/history.
"""

from __future__ import annotations

import hashlib
import os
import struct
import threading
import zlib
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from scripts.create_test_images import _make_mft_record, _pack_usa_fixup, make_jpeg, make_mp4, make_pdf
from ssd_recovery.carving import FileCarver
from ssd_recovery.database import RecoveryDatabase
from ssd_recovery.disk_io import ImageDiskReader, check_trim_status, inspect_image_file
from ssd_recovery.engine import RecoveryScanner, RecoveryWriter
from ssd_recovery.gui import MainWindow
from ssd_recovery.imaging import DiskImager, verify_image_sha256
from ssd_recovery.models import ScanMode
from ssd_recovery.os_filter import is_windows_os_file


def test_windows_os_filter_protects_personal_files():
    # OS noise -> hidden
    assert is_windows_os_file("kernel32.dll", "OLD_WIN/Windows/System32", "dll") is True
    assert is_windows_os_file("pagefile.sys", "OLD_WIN", "sys") is True
    assert is_windows_os_file("setup.exe", "OLD_WIN/Program Files/App", "exe") is True
    assert is_windows_os_file("explorer.exe", "Windows", "exe") is True
    assert is_windows_os_file("bootmgr", "", "") is True
    assert is_windows_os_file("sysmain.mui", "Windows/System32/en-US", "mui") is True

    # Personal user data -> ALWAYS kept!
    assert is_windows_os_file("family.jpg", "OLD_WIN/Users/Daman/Pictures", "jpg") is False
    assert is_windows_os_file("aadhaar.pdf", "OLD_WIN/Users/Daman/Documents", "pdf") is False
    assert is_windows_os_file("wedding.mp4", "OLD_WIN/Users/Daman/Videos", "mp4") is False
    assert is_windows_os_file("notes.txt", "OLD_WIN/Users/Daman/Desktop", "txt") is False
    assert is_windows_os_file("backup.zip", "OLD_WIN/Users/Daman/Downloads", "zip") is False
    assert is_windows_os_file("song.mp3", "OLD_WIN/MyMusic", "mp3") is False


def test_repartitioned_ssd_scenario_new_d_over_old_windows_and_personal(tmp_path: Path):
    """Simulate Disk 1 (256GB-style):
    - Current active MBR NTFS partition (D:) at 1 MB..5 MB
    - Old deleted Windows 10 NTFS partition (with Users/Daman personal files + Windows/System32 OS noise)
      whose surviving $MFT + data sit at 6 MB..14 MB!
    """
    sec = 512
    csize = 4096
    disk_size = 16 * 1024 * 1024
    img = bytearray(disk_size)

    def write_ntfs_boot(part_off: int, part_bytes: int, mft_lcn: int) -> None:
        b = bytearray(512)
        b[0:3] = b"\xeb\x52\x90"
        b[3:11] = b"NTFS    "
        struct.pack_into("<H", b, 0x0B, sec)
        struct.pack_into("<B", b, 0x0D, csize // sec)
        struct.pack_into("<Q", b, 0x28, (part_bytes // sec) - 1)
        struct.pack_into("<Q", b, 0x30, mft_lcn)
        struct.pack_into("<b", b, 0x40, -10)
        b[510:512] = b"\x55\xaa"
        img[part_off : part_off + 512] = b
        img[part_off + part_bytes - 512 : part_off + part_bytes] = b

    # 1. Current D: NTFS partition (1 MB .. 5 MB) in MBR
    d_start, d_size = 1 * 1024 * 1024, 4 * 1024 * 1024
    write_ntfs_boot(d_start, d_size, 4)
    d_mft = d_start + 4 * csize
    img[d_mft : d_mft + 1024] = _make_mft_record(0, "$MFT", 5, True, False, None, 4, 8, 8 * csize)
    img[d_mft + 5 * 1024 : d_mft + 6 * 1024] = _make_mft_record(5, ".", 5, True, True)
    img[d_mft + 30 * 1024 : d_mft + 31 * 1024] = _make_mft_record(
        30, "new_d_marker.txt", 5, True, False, resident_data=b"Current D drive"
    )
    # MBR entry pointing ONLY to current D:
    img[446 + 4] = 0x07
    struct.pack_into("<II", img, 446 + 8, d_start // sec, d_size // sec)
    img[510:512] = b"\x55\xaa"

    # 2. Old deleted Windows 10 NTFS partition (6 MB .. 14 MB) — NOT in MBR!
    old_start, old_size = 6 * 1024 * 1024, 8 * 1024 * 1024
    write_ntfs_boot(old_start, old_size, 4)
    omft = old_start + 4 * csize
    img[omft : omft + 1024] = _make_mft_record(0, "$MFT", 5, True, False, None, 4, 16, 16 * csize)
    img[omft + 5 * 1024 : omft + 6 * 1024] = _make_mft_record(5, ".", 5, True, True)
    img[omft + 25 * 1024 : omft + 26 * 1024] = _make_mft_record(25, "Users", 5, True, True)
    img[omft + 26 * 1024 : omft + 27 * 1024] = _make_mft_record(26, "Daman", 25, True, True)
    img[omft + 27 * 1024 : omft + 28 * 1024] = _make_mft_record(27, "Pictures", 26, True, True)
    img[omft + 28 * 1024 : omft + 29 * 1024] = _make_mft_record(28, "Documents", 26, True, True)
    img[omft + 29 * 1024 : omft + 30 * 1024] = _make_mft_record(29, "Windows", 5, True, True)
    img[omft + 30 * 1024 : omft + 31 * 1024] = _make_mft_record(30, "System32", 29, True, True)

    # Personal photo & PDF
    jpg = make_jpeg((250, 120, 40))
    pdf = make_pdf("Personal ID Backup")
    img[old_start + 40 * csize : old_start + 40 * csize + len(jpg)] = jpg
    img[old_start + 42 * csize : old_start + 42 * csize + len(pdf)] = pdf

    img[omft + 31 * 1024 : omft + 32 * 1024] = _make_mft_record(31, "family_photo.jpg", 27, False, False, None, 40, 1, len(jpg))
    img[omft + 32 * 1024 : omft + 33 * 1024] = _make_mft_record(32, "important_doc.pdf", 28, False, False, None, 42, 1, len(pdf))
    # Windows OS noise (must be flagged as OS file!)
    img[omft + 33 * 1024 : omft + 34 * 1024] = _make_mft_record(33, "kernel32.dll", 30, True, False, resident_data=b"MZ_FAKE_DLL")
    img[omft + 34 * 1024 : omft + 35 * 1024] = _make_mft_record(34, "pagefile.sys", 5, True, False, resident_data=b"PAGEFILE")

    img_path = tmp_path / "repartitioned_256_sim.img"
    img_path.write_bytes(img)
    disk = inspect_image_file(img_path)
    db = RecoveryDatabase(tmp_path / "repart.db")

    sid = RecoveryScanner(db).scan(disk, ScanMode.FULL_DISK)
    parts = db.get_lost_partitions(sid)
    assert len(parts) == 2

    # With hide_os_files=True -> ONLY personal files (and D: marker), NO kernel32.dll / pagefile.sys!
    personal = db.query_files(sid, hide_os_files=True)
    p_names = {f.name for f in personal}
    assert "family_photo.jpg" in p_names
    assert "important_doc.pdf" in p_names
    assert "kernel32.dll" not in p_names
    assert "pagefile.sys" not in p_names

    # Summary accurately counts flagged OS files
    summary = db.get_session_summary(sid)
    assert summary.os_files_count >= 2

    # Recover personal files only
    out_dir = tmp_path / "personal_out"
    res = RecoveryWriter(db).recover_files(
        sid, disk, [f for f in personal if f.name in ("family_photo.jpg", "important_doc.pdf")], out_dir
    )
    assert res.recovered_ok == 2
    rec_jpg = next(Path(p) for p in res.recovered_paths if p.endswith("family_photo.jpg"))
    assert rec_jpg.read_bytes() == jpg
    db.close()


def test_resumable_disk_imaging_and_sha256_verification(tmp_path: Path):
    """Simulate an interrupted image at 2 MB, resume to full 4 MB, and verify exact SHA-256."""
    src = tmp_path / "src_4mb.img"
    payload = os.urandom(4 * 1024 * 1024)
    src.write_bytes(payload)
    expected_sha = hashlib.sha256(payload).hexdigest()

    out_img = tmp_path / "backup.img"
    disk = inspect_image_file(src)
    imager = DiskImager(chunk_size=1024 * 1024)

    # First pass: cancel after 2 MB copied (simulate USB cable unplug)
    cancel = threading.Event()
    def _stop_halfway(copied, _tot, _spd, _bad, _msg):
        if copied >= 2 * 1024 * 1024:
            cancel.set()

    res1 = imager.create_image(disk, out_img, progress_cb=_stop_halfway, cancel_event=cancel)
    assert res1.cancelled is True
    assert res1.bytes_copied == 2 * 1024 * 1024

    # Second pass: resume from checkpoint and verify SHA-256!
    res2 = imager.create_image(disk, out_img, resume=True, verify_after=True)
    assert res2.cancelled is False
    assert res2.resumed is True
    assert res2.verified is True
    assert res2.sha256 == expected_sha

    ok, actual_sha = verify_image_sha256(out_img)
    assert ok is True
    assert actual_sha == expected_sha


def test_carve_wmv_3gp_and_ogg(tmp_path: Path):
    """Verify newly added WMV (ASF), 3GP, and OGG signatures carve cleanly."""
    # 1. WMV (ASF header + File Properties GUID with exact size 512)
    wmv_total = 512
    fp_guid = bytes.fromhex("a1dcab8c47a9cf118ee400c00c205365")
    wmv = bytearray(wmv_total)
    wmv[0:16] = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
    struct.pack_into("<Q", wmv, 16, 128)  # header object size
    wmv[30:46] = fp_guid
    struct.pack_into("<Q", wmv, 70, wmv_total)
    wmv[100:103] = b"WMV"

    # 2. 3GP video (ISO BMFF brand 3gp5)
    vid_3gp = make_mp4(b"3gp5")

    # 3. OGG (2 valid pages, second with EOS flag 0x04)
    p1 = b"OggS\x00\x02" + b"\x00" * 20 + b"\x01\x10" + b"A" * 16
    p2 = b"OggS\x00\x04" + b"\x00" * 20 + b"\x01\x10" + b"B" * 16
    ogg = p1 + p2

    img = tmp_path / "extra_formats.img"
    buf = bytearray()
    for blob in (bytes(wmv), vid_3gp, ogg):
        buf.extend(blob)
        buf.extend(b"\x00" * ((4096 - (len(blob) % 4096)) % 4096))
    img.write_bytes(buf)

    with ImageDiskReader(img) as r:
        found, _ = FileCarver().carve(r)
    exts = {f.extension for f in found}
    assert {"wmv", "3gp", "ogg"}.issubset(exts), f"Got extensions: {exts}"


def test_trim_check_and_theme_toggle(tmp_path: Path):
    rep = check_trim_status(None)
    assert rep.summary

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "v2_gui.db"
    win = MainWindow(db_path=db_path)
    assert win.current_theme == "dark"
    win._toggle_theme()
    assert win.current_theme == "light"
    assert win.db.get_setting("theme") == "light"
    assert win.hide_os_chk.isChecked() is True
    win.close()
