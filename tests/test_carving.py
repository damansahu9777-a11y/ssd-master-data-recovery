"""Tests for RAW file carving across photos, videos, documents, audio, and archives."""

from pathlib import Path

from scripts.create_test_images import build_raw_carving_samples
from ssd_recovery.carving import FileCarver
from ssd_recovery.carving.native_accel import get_native_scanner
from ssd_recovery.disk_io import ImageDiskReader


def test_native_scanner_loaded_and_zero_counting():
    ns = get_native_scanner()
    assert ns.available is True
    buf = b"\x00" * 4096 + b"\x01" * 4096 + b"\x00" * 4096
    assert ns.count_zero_blocks(buf, 4096) == 2


def test_carver_recovers_all_requested_formats(tmp_path: Path):
    samples = build_raw_carving_samples()
    img = tmp_path / "carve_test.img"
    buf = bytearray()
    for _name, data in samples.items():
        buf.extend(data)
        pad = (4096 - (len(data) % 4096)) % 4096
        buf.extend(b"\x00" * pad)
    # Add trailing TRIM-zeroed region
    buf.extend(b"\x00" * (2 * 1024 * 1024))
    img.write_bytes(buf)

    carver = FileCarver()
    with ImageDiskReader(img) as r:
        found, zero_ratio = carver.carve(r)

    exts = {f.extension for f in found}
    expected = {
        "jpg", "png", "bmp", "gif", "pdf",
        "docx", "xlsx", "pptx", "zip", "rar", "7z",
        "mp4", "mov", "avi", "mkv",
        "mp3", "wav", "aac",
    }
    missing = expected - exts
    assert not missing, f"Missing carved extensions: {missing} (got {sorted(exts)})"
    assert zero_ratio > 0.5
