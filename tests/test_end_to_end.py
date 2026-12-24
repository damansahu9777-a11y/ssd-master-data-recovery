"""End-to-end test: deleted GPT NTFS SSD image -> scan -> preview -> recover -> verify -> report."""

import hashlib
from pathlib import Path

from scripts.create_test_images import build_deleted_ntfs_gpt_image, make_jpeg
from ssd_recovery.database import RecoveryDatabase
from ssd_recovery.disk_io import ImageDiskReader, inspect_image_file
from ssd_recovery.engine import (
    RecoveryScanner,
    RecoveryWriter,
    build_preview,
    export_csv_report,
    export_html_report,
    export_json_report,
)
from ssd_recovery.imaging import DiskImager
from ssd_recovery.models import ScanMode


def test_full_deleted_partition_recovery_pipeline(tmp_path: Path):
    img_path = build_deleted_ntfs_gpt_image(tmp_path / "ssd_256_sim.img")
    db = RecoveryDatabase(tmp_path / "scan.db")
    disk = inspect_image_file(img_path)

    # 1. Deep Scan (Lost Partition + NTFS $MFT + RAW Carving)
    scanner = RecoveryScanner(db)
    sid = scanner.scan(disk, ScanMode.DEEP)

    parts = db.get_lost_partitions(sid)
    assert len(parts) == 1, f"Expected exactly 1 NTFS partition, got {parts}"
    assert parts[0].filesystem == "NTFS"
    assert parts[0].start_offset == 1 * 1024 * 1024

    files = db.query_files(sid)
    by_name = {f.name: f for f in files}
    assert "beach_sunset.jpg" in by_name
    assert "contract_deleted.docx" in by_name
    assert "small_note.txt" in by_name
    assert "trimmed_video.mp4" in by_name

    # Verify original folder tree reconstructed!
    assert "Photos/2024_Trip" in by_name["beach_sunset.jpg"].folder_path
    assert "Documents" in by_name["contract_deleted.docx"].folder_path
    assert by_name["contract_deleted.docx"].is_deleted is True

    # Verify TRIM-zeroed file is HONESTLY flagged instead of falsely claiming recoverable!
    assert by_name["trimmed_video.mp4"].status == "TRIM-Zeroed"
    assert by_name["trimmed_video.mp4"].probability <= 10

    # Verify live photo preview works
    with ImageDiskReader(img_path) as r:
        prev = build_preview(r, by_name["beach_sunset.jpg"])
        assert prev.kind == "image"
        assert prev.image_bytes is not None and len(prev.image_bytes) > 100

    # Verify safe recovery writes exact original bytes & preserves folders
    recover_dir = tmp_path / "recovered_out"
    writer = RecoveryWriter(db)
    res = writer.recover_files(sid, disk, list(by_name.values()), recover_dir, preserve_folders=True)
    assert res.recovered_ok >= 3
    assert res.zeroed_warnings >= 1

    expected_jpg = make_jpeg((10, 200, 120))
    recovered_jpg = recover_dir / "MY_256GB_SSD" / "Photos" / "2024_Trip" / "beach_sunset.jpg"
    assert recovered_jpg.is_file()
    assert recovered_jpg.read_bytes() == expected_jpg

    recovered_note = recover_dir / "MY_256GB_SSD" / "Documents" / "small_note.txt"
    assert recovered_note.read_bytes() == b"Hello from resident NTFS MFT attribute!"

    # Verify non-overwrite on second recovery run
    res2 = writer.recover_files(sid, disk, [by_name["small_note.txt"]], recover_dir, preserve_folders=True)
    assert res2.recovered_ok == 1
    assert Path(res2.recovered_paths[0]).name != "small_note.txt"
    assert Path(res2.recovered_paths[0]).exists()

    # Verify reports export cleanly
    h = export_html_report(db, sid, tmp_path / "report.html")
    j = export_json_report(db, sid, tmp_path / "report.json")
    c = export_csv_report(db, sid, tmp_path / "report.csv")
    assert h.stat().st_size > 500
    assert j.stat().st_size > 500
    assert c.stat().st_size > 200
    db.close()


def test_disk_imager_with_simulated_bad_sector(tmp_path: Path):
    img_path = build_deleted_ntfs_gpt_image(tmp_path / "src.img")
    out_img = tmp_path / "backup.img"
    disk = inspect_image_file(img_path)

    bad_range = (4096 * 20, 512)
    with ImageDiskReader(img_path, simulated_bad_ranges=[bad_range]) as bad_reader:
        imager = DiskImager(chunk_size=1024 * 1024)
        res = imager.create_image(disk, out_img, reader_override=bad_reader)

    assert out_img.is_file()
    assert res.bytes_copied == img_path.stat().st_size
    assert res.bad_sectors_count >= 1
    assert Path(res.map_path).is_file()
    assert len(res.sha256) == 64
