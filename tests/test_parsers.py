"""Tests for GPT/MBR partition parsing, lost boot-sector detection, and real mkfs images."""

from pathlib import Path
import shutil
import pytest

from scripts.create_test_images import build_deleted_ntfs_gpt_image, build_real_mkfs_images
from ssd_recovery.disk_io import ImageDiskReader
from ssd_recovery.parsers import (
    parse_exfat_volume,
    parse_fat32_volume,
    parse_ntfs_boot_sector,
    parse_ntfs_volume,
    parse_partition_table,
    probe_filesystem_at,
)


@pytest.mark.skipif(
    not (shutil.which("mkfs.ntfs") and shutil.which("mkfs.vfat") and shutil.which("mkfs.exfat")),
    reason="Linux mkfs tools (mkfs.ntfs, mkfs.vfat, mkfs.exfat) required",
)
def test_real_mkfs_boot_sectors_and_parsers(tmp_path: Path):
    imgs = build_real_mkfs_images(tmp_path)
    assert "ntfs" in imgs and "fat32" in imgs and "exfat" in imgs

    with ImageDiskReader(imgs["ntfs"]) as r:
        bs = probe_filesystem_at(r, 0)
        assert bs is not None and bs.filesystem == "NTFS"
        label, files = parse_ntfs_volume(r, bs)
        assert label == "REAL_NTFS"
        assert isinstance(files, list)

    with ImageDiskReader(imgs["fat32"]) as r:
        bs = probe_filesystem_at(r, 0)
        assert bs is not None and bs.filesystem == "FAT32"
        label, files = parse_fat32_volume(r, bs)
        assert "REALFAT32" in label
        assert isinstance(files, list)

    with ImageDiskReader(imgs["exfat"]) as r:
        bs = probe_filesystem_at(r, 0)
        assert bs is not None and bs.filesystem == "exFAT"
        label, files = parse_exfat_volume(r, bs)
        assert label == "REAL_EXFAT"
        assert isinstance(files, list)


def test_deleted_ntfs_backup_boot_sector_recovery(tmp_path: Path):
    img = build_deleted_ntfs_gpt_image(tmp_path / "del_ntfs.img")
    with ImageDiskReader(img) as r:
        scheme, parts = parse_partition_table(r)
        assert scheme == "GPT"
        assert len(parts) == 0  # Primary GPT table is EMPTY (deleted partition!)

        # Validate backup NTFS boot sector at last sector of the old volume!
        part_start = 1 * 1024 * 1024
        part_size = 12 * 1024 * 1024
        backup_off = part_start + part_size - 512
        sec = r.read_at(backup_off, 512)
        bs = parse_ntfs_boot_sector(sec, backup_off, r.size_bytes, is_backup=True)
        assert bs is not None
        assert bs.start_offset == part_start
        assert bs.filesystem == "NTFS"
