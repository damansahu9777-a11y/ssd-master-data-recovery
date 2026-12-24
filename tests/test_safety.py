"""Tests for strict read-only and destination safety guardrails."""

from pathlib import Path
import pytest

from ssd_recovery.models import DiskInfo
from ssd_recovery.safety import (
    SafetyViolationError,
    ensure_read_only_mode,
    get_unique_destination_path,
    sanitize_filename,
    sanitize_relative_folder,
    verify_safe_destination,
)


def test_read_only_mode_blocks_write_modes():
    ensure_read_only_mode("rb")
    ensure_read_only_mode("r")
    for bad in ("wb", "r+b", "ab", "w", "a", "x+"):
        with pytest.raises(SafetyViolationError):
            ensure_read_only_mode(bad)


def test_destination_blocked_on_same_mount(tmp_path: Path, monkeypatch):
    import sys
    import ssd_recovery.safety as safety_mod

    src_mount = tmp_path / "source_ssd"
    src_mount.mkdir()
    src = DiskInfo(
        device_id="\\\\.\\PhysicalDrive1" if sys.platform == "win32" else "/dev/sdb",
        model="Test 256GB SSD",
        serial="123",
        interface="USB",
        media_type="SSD",
        size_bytes=256 * 1024**3,
        mount_points=[str(src_mount)],
    )
    ok, msg = verify_safe_destination(src, src_mount / "recovered")
    assert not ok
    assert "SAFETY BLOCK" in msg

    other_drive = tmp_path / "other_hdd"
    other_drive.mkdir()
    if sys.platform == "win32":
        monkeypatch.setattr(safety_mod, "_get_windows_physical_drive_for_path", lambda _p: "\\\\.\\PhysicalDrive2")
    ok2, _ = verify_safe_destination(src, other_drive)
    assert ok2

    if sys.platform == "win32":
        monkeypatch.setattr(safety_mod, "_get_windows_physical_drive_for_path", lambda _p: "\\\\.\\PhysicalDrive1")
        ok3, msg3 = verify_safe_destination(src, other_drive)
        assert not ok3
        assert "SAFETY BLOCK" in msg3


def test_unique_destination_never_overwrites(tmp_path: Path):
    f1 = tmp_path / "photo.jpg"
    f1.write_bytes(b"original")
    f2 = get_unique_destination_path(f1)
    assert f2 != f1
    assert not f2.exists()
    f2.write_bytes(b"second")
    f3 = get_unique_destination_path(f1)
    assert f3 not in (f1, f2)
    assert f1.read_bytes() == b"original"


def test_sanitize_prevents_path_traversal():
    assert ".." not in sanitize_relative_folder("../../Windows/System32/../../Photos/2024").parts
    assert sanitize_filename("CON.txt").startswith("_")
    assert "/" not in sanitize_filename("a/b\\c:d*e?.jpg")
