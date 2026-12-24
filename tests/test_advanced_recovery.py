"""Advanced forensic recovery tests: Backup GPT, orphaned NTFS $MFT, fragmented NTFS,
FAT32 LFN/deleted, exFAT NoFatChain/deleted, bad-sector recovery, and --check-env.
"""

from __future__ import annotations

import struct
import subprocess
import sys
import uuid
import zlib
from pathlib import Path

from scripts.create_test_images import _make_mft_record, _pack_usa_fixup, build_deleted_ntfs_gpt_image
from ssd_recovery.database import RecoveryDatabase
from ssd_recovery.disk_io import ImageDiskReader, inspect_image_file
from ssd_recovery.engine import RecoveryScanner, RecoveryWriter
from ssd_recovery.models import DataRun, RecoverableFile, ScanMode
from ssd_recovery.parsers import (
    BootSectorInfo,
    parse_exfat_volume,
    parse_fat32_volume,
    parse_ntfs_boot_sector,
    parse_ntfs_volume,
    parse_partition_table,
)


def _encode_ntfs_run(clusters: int, rel_lcn: int) -> bytes:
    len_b = clusters.to_bytes(2, "little", signed=False)
    off_b = rel_lcn.to_bytes(2, "little", signed=True)
    return bytes([(len(off_b) << 4) | len(len_b)]) + len_b + off_b


def test_backup_gpt_recovery_when_primary_gpt_wiped(tmp_path: Path):
    """If the primary GPT header at LBA 1 is wiped, backup GPT at the end of disk recovers the entry."""
    sec = 512
    total_secs = 2048
    img = bytearray(total_secs * sec)

    # Protective MBR
    img[446 + 4] = 0xEE
    struct.pack_into("<II", img, 446 + 8, 1, total_secs - 1)
    img[510:512] = b"\x55\xaa"

    # Build partition entry array (Microsoft Basic Data starting at LBA 100..1900)
    entries = bytearray(128 * 128)
    basic_guid = uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7").bytes_le
    part_guid = uuid.uuid4().bytes_le
    entries[0:16] = basic_guid
    entries[16:32] = part_guid
    struct.pack_into("<QQ", entries, 32, 100, 1900)
    name_u16 = "OLD_SSD_DATA".encode("utf-16le")
    entries[56 : 56 + len(name_u16)] = name_u16

    # Write backup entries at LBA (total_secs - 33) and backup GPT header at last LBA
    b_entries_lba = total_secs - 33
    img[b_entries_lba * sec : b_entries_lba * sec + len(entries)] = entries

    last_lba = total_secs - 1
    bhdr = bytearray(92)
    bhdr[0:8] = b"EFI PART"
    struct.pack_into("<III", bhdr, 8, 0x00010000, 92, 0)
    struct.pack_into("<QQQQ", bhdr, 24, last_lba, 1, 34, total_secs - 34)
    struct.pack_into("<QIII", bhdr, 72, b_entries_lba, 128, 128, zlib.crc32(entries) & 0xFFFFFFFF)
    struct.pack_into("<I", bhdr, 16, zlib.crc32(bhdr) & 0xFFFFFFFF)
    img[last_lba * sec : last_lba * sec + 92] = bhdr

    # Note: LBA 1 (primary GPT) is left ALL ZEROS!
    path = tmp_path / "backup_gpt.img"
    path.write_bytes(img)

    with ImageDiskReader(path) as r:
        scheme, parts = parse_partition_table(r)
        assert scheme == "GPT (Backup)"
        assert len(parts) == 1
        assert parts[0].start_lba == 100
        assert parts[0].end_lba == 1900
        assert parts[0].label == "OLD_SSD_DATA"
        assert "Backup GPT" in parts[0].status


def test_orphaned_ntfs_mft_recovery_without_boot_sectors(tmp_path: Path):
    """Wipe BOTH primary AND backup NTFS boot sectors and confirm scanner still recovers files & folders."""
    img_path = build_deleted_ntfs_gpt_image(tmp_path / "no_boot.img")
    raw = bytearray(img_path.read_bytes())

    part_start = 1 * 1024 * 1024
    part_size = 12 * 1024 * 1024
    # Zero out primary boot sector AND backup boot sector completely!
    raw[part_start : part_start + 512] = b"\x00" * 512
    raw[part_start + part_size - 512 : part_start + part_size] = b"\x00" * 512
    img_path.write_bytes(raw)

    db = RecoveryDatabase(tmp_path / "orphan.db")
    disk = inspect_image_file(img_path)
    sid = RecoveryScanner(db).scan(disk, ScanMode.LOST_PARTITION)

    files = db.query_files(sid)
    by_name = {f.name: f for f in files}
    assert "small_note.txt" in by_name
    assert "beach_sunset.jpg" in by_name
    assert "contract_deleted.docx" in by_name
    assert "Photos/2024_Trip" in by_name["beach_sunset.jpg"].folder_path
    assert by_name["contract_deleted.docx"].is_deleted is True

    # Verify resident file recovers byte-for-byte even with zero boot sectors!
    out_dir = tmp_path / "orphan_out"
    res = RecoveryWriter(db).recover_files(sid, disk, [by_name["small_note.txt"], by_name["beach_sunset.jpg"]], out_dir)
    assert res.recovered_ok == 2
    txt_hit = next(Path(p) for p in res.recovered_paths if p.endswith("small_note.txt"))
    assert txt_hit.read_bytes() == b"Hello from resident NTFS MFT attribute!"
    db.close()


def test_ntfs_fragmented_multi_run_recovery(tmp_path: Path):
    """Verify NTFS parser & writer reassemble a non-resident file split across two non-contiguous clusters."""
    sector_size = 512
    cluster_size = 4096
    part_start = 0
    disk_size = 4 * 1024 * 1024
    img = bytearray(disk_size)

    boot = bytearray(512)
    boot[0:3] = b"\xeb\x52\x90"
    boot[3:11] = b"NTFS    "
    struct.pack_into("<H", boot, 0x0B, sector_size)
    struct.pack_into("<B", boot, 0x0D, cluster_size // sector_size)
    struct.pack_into("<Q", boot, 0x28, (disk_size // sector_size) - 1)
    struct.pack_into("<Q", boot, 0x30, 4)  # $MFT at cluster 4
    struct.pack_into("<b", boot, 0x40, -10)
    boot[510:512] = b"\x55\xaa"
    img[0:512] = boot

    frag_a = b"A" * 4096
    frag_b = b"B" * 1500
    img[20 * cluster_size : 21 * cluster_size] = frag_a
    img[50 * cluster_size : 50 * cluster_size + len(frag_b)] = frag_b

    mft_off = 4 * cluster_size
    img[mft_off : mft_off + 1024] = _make_mft_record(0, "$MFT", 5, True, False, None, 4, 8, 8 * cluster_size)
    img[mft_off + 5 * 1024 : mft_off + 6 * 1024] = _make_mft_record(5, ".", 5, True, True)

    # Craft fragmented record 30: run 1 -> LCN 20 (1 cluster), run 2 -> rel +30 (LCN 50, 1 cluster)
    rec = bytearray(_make_mft_record(30, "split_file.bin", 5, True, False))
    end_pos = rec.find(b"\xff\xff\xff\xff", 56)
    runs = _encode_ntfs_run(1, 20) + _encode_ntfs_run(1, 30) + b"\x00"
    pad = (8 - ((64 + len(runs)) % 8)) % 8
    dlen = 64 + len(runs) + pad
    real_size = len(frag_a) + len(frag_b)
    struct.pack_into("<II", rec, end_pos, 0x80, dlen)
    rec[end_pos + 8] = 1
    struct.pack_into("<QQ", rec, end_pos + 16, 0, 1)
    struct.pack_into("<H", rec, end_pos + 32, 64)
    struct.pack_into("<QQQ", rec, end_pos + 40, 2 * cluster_size, real_size, real_size)
    rec[end_pos + 64 : end_pos + 64 + len(runs)] = runs
    struct.pack_into("<I", rec, end_pos + dlen, 0xFFFFFFFF)
    usa_off = struct.unpack_from("<H", rec, 4)[0]
    rec[510:512] = rec[usa_off + 2 : usa_off + 4]
    rec[1022:1024] = rec[usa_off + 4 : usa_off + 6]
    _pack_usa_fixup(rec)
    img[mft_off + 30 * 1024 : mft_off + 31 * 1024] = rec

    img_path = tmp_path / "frag_ntfs.img"
    img_path.write_bytes(img)
    disk = inspect_image_file(img_path)

    with ImageDiskReader(img_path) as r:
        bs = parse_ntfs_boot_sector(r.read_at(0, 512), 0, r.size_bytes)
        assert bs is not None
        _, files = parse_ntfs_volume(r, bs)

    target = next(f for f in files if f.name == "split_file.bin")
    assert len(target.data_runs) == 2
    assert "Fragmented" in target.notes

    db = RecoveryDatabase(tmp_path / "frag.db")
    sid = db.create_session(disk.device_id, disk.model, disk.size_bytes, 512, "quick")
    out_dir = tmp_path / "frag_out"
    res = RecoveryWriter(db).recover_files(sid, disk, [target], out_dir)
    assert res.recovered_ok == 1
    assert Path(res.recovered_paths[0]).read_bytes() == frag_a + frag_b
    db.close()


def test_fat32_lfn_and_deleted_entry_recovery(tmp_path: Path):
    """Build a synthetic FAT32 volume with a subfolder, LFN active file, and deleted (0xE5) file."""
    bps = 512
    spc = 1
    cluster_size = bps * spc
    reserved = 32
    num_fats = 2
    fat_secs = 64
    total_secs = 70_000
    data_off = (reserved + num_fats * fat_secs) * bps

    img = bytearray(data_off + 16 * cluster_size)
    # Minimal valid FAT32 boot sector
    img[0:3] = b"\xeb\x58\x90"
    struct.pack_into("<H", img, 0x0B, bps)
    img[0x0D] = spc
    struct.pack_into("<H", img, 0x0E, reserved)
    img[0x10] = num_fats
    struct.pack_into("<I", img, 0x20, total_secs)
    struct.pack_into("<I", img, 0x24, fat_secs)
    struct.pack_into("<I", img, 0x2C, 2)  # root cluster 2
    img[0x42] = 0x29
    img[0x47:0x52] = b"FAT32TEST  "
    img[0x52:0x5A] = b"FAT32   "
    img[510:512] = b"\x55\xaa"

    fat_off = reserved * bps
    def set_fat(cluster: int, val: int) -> None:
        struct.pack_into("<I", img, fat_off + cluster * 4, val)

    set_fat(2, 0x0FFFFFFF)  # Root
    set_fat(3, 0x0FFFFFFF)  # Subfolder "TRIP"
    set_fat(4, 0x0FFFFFFF)  # Active LFN file "Holiday_Photo.jpg"
    set_fat(5, 0)           # Deleted file cluster cleared in FAT

    def make_lfn(seq: int, text: str) -> bytes:
        u16 = (text + "\x00").encode("utf-16le").ljust(26, b"\xff")
        e = bytearray(32)
        e[0] = seq
        e[1:11] = u16[0:10]
        e[11] = 0x0F
        e[14:26] = u16[10:22]
        e[28:32] = u16[22:26]
        return bytes(e)

    def make_short(name8: bytes, ext3: bytes, attr: int, cluster: int, size: int) -> bytes:
        e = bytearray(32)
        e[0:8] = name8.ljust(8, b" ")
        e[8:11] = ext3.ljust(3, b" ")
        e[11] = attr
        struct.pack_into("<H", e, 20, (cluster >> 16) & 0xFFFF)
        struct.pack_into("<H", e, 26, cluster & 0xFFFF)
        struct.pack_into("<I", e, 28, size)
        return bytes(e)

    # Root directory (cluster 2): subfolder TRIP -> cluster 3
    root_off = data_off
    img[root_off : root_off + 32] = make_short(b"TRIP", b"", 0x10, 3, 0)

    # Subfolder TRIP (cluster 3): LFN + active file + deleted file
    trip_off = data_off + cluster_size
    trip_entries = (
        make_lfn(0x42, ".jpg")
        + make_lfn(0x01, "Holiday_Photo")
        + make_short(b"HOLIDA~1", b"JPG", 0x20, 4, 24)
        + make_short(b"\xe5LDNOTE", b"TXT", 0x20, 5, 19)
    )
    img[trip_off : trip_off + len(trip_entries)] = trip_entries

    img[data_off + 2 * cluster_size : data_off + 2 * cluster_size + 24] = b"\xff\xd8\xff\xe0" + b"JPEGDATA" * 2 + b"\xff\xd9"
    img[data_off + 3 * cluster_size : data_off + 3 * cluster_size + 19] = b"Deleted FAT32 note!"

    path = tmp_path / "fat32_lfn.img"
    path.write_bytes(img)

    with ImageDiskReader(path) as r:
        bs = BootSectorInfo("FAT32", 0, len(img), bps, cluster_size, label="FAT32TEST")
        label, files = parse_fat32_volume(r, bs)

    assert label == "FAT32TEST"
    by_name = {f.name: f for f in files}
    assert "Holiday_Photo.jpg" in by_name
    assert "TRIP" in by_name["Holiday_Photo.jpg"].folder_path
    assert "_LDNOTE.TXT" in by_name
    assert by_name["_LDNOTE.TXT"].is_deleted is True


def test_exfat_nofatchain_and_deleted_entry_recovery(tmp_path: Path):
    """Build a synthetic exFAT volume with a subfolder, active NoFatChain file, and deleted (0x05) file."""
    bps_shift = 9   # 512 bytes
    spc_shift = 3   # 4096-byte clusters
    bps = 1 << bps_shift
    cluster_size = 1 << (bps_shift + spc_shift)
    fat_off_sec = 24
    fat_len_sec = 8
    heap_off_sec = 32
    root_cluster = 2

    img = bytearray((heap_off_sec * bps) + 12 * cluster_size)
    img[3:11] = b"EXFAT   "
    struct.pack_into("<Q", img, 72, len(img) // bps)
    struct.pack_into("<I", img, 80, fat_off_sec)
    struct.pack_into("<I", img, 84, fat_len_sec)
    struct.pack_into("<I", img, 88, heap_off_sec)
    struct.pack_into("<I", img, 92, 12)
    struct.pack_into("<I", img, 96, root_cluster)
    img[108] = bps_shift
    img[109] = spc_shift
    img[110] = 1
    img[510:512] = b"\x55\xaa"

    heap_off = heap_off_sec * bps

    def make_file_set(name: str, cluster: int, size: int, is_dir: bool = False, deleted: bool = False) -> bytes:
        name_u16 = name.encode("utf-16le").ljust(30, b"\x00")
        fe = bytearray(32)
        fe[0] = 0x05 if deleted else 0x85
        fe[1] = 2  # 1 stream + 1 name entry
        struct.pack_into("<H", fe, 4, 0x10 if is_dir else 0x20)

        se = bytearray(32)
        se[0] = 0x40 if deleted else 0xC0
        se[1] = 0x02  # NoFatChain contiguous!
        se[3] = len(name)
        struct.pack_into("<I", se, 20, cluster)
        struct.pack_into("<Q", se, 24, size)

        ne = bytearray(32)
        ne[0] = 0x41 if deleted else 0xC1
        ne[2:32] = name_u16[:30]
        return bytes(fe + se + ne)

    # Volume label entry (0x83) + folder "DOCS" (cluster 3)
    lbl = bytearray(32)
    lbl[0] = 0x83
    lbl[1] = 7
    lbl[2 : 2 + 14] = "MYEXFAT".encode("utf-16le")
    img[heap_off : heap_off + 32] = lbl
    img[heap_off + 32 : heap_off + 128] = make_file_set("DOCS", 3, cluster_size, is_dir=True)

    # Inside DOCS (cluster 3): active file + deleted file
    docs_off = heap_off + cluster_size
    docs_set = make_file_set("active.pdf", 4, 21, deleted=False) + make_file_set("lost.mp4", 5, 22, deleted=True)
    img[docs_off : docs_off + len(docs_set)] = docs_set

    img[heap_off + 2 * cluster_size : heap_off + 2 * cluster_size + 21] = b"%PDF-1.4 exFAT active"
    img[heap_off + 3 * cluster_size : heap_off + 3 * cluster_size + 22] = b"exFAT deleted mp4 data"

    path = tmp_path / "exfat_test.img"
    path.write_bytes(img)

    with ImageDiskReader(path) as r:
        bs = BootSectorInfo("exFAT", 0, len(img), bps, cluster_size)
        label, files = parse_exfat_volume(r, bs)

    assert label == "MYEXFAT"
    by_name = {f.name: f for f in files}
    assert "active.pdf" in by_name
    assert "DOCS" in by_name["active.pdf"].folder_path
    assert "lost.mp4" in by_name
    assert by_name["lost.mp4"].is_deleted is True


def test_recovery_writer_survives_bad_sector_and_flags_partial(tmp_path: Path):
    """If a file hits an unreadable sector during recovery, writer must not crash and must flag Partial."""
    img = tmp_path / "bad_sec.img"
    img.write_bytes(b"Z" * 16384)
    disk = inspect_image_file(img)
    db = RecoveryDatabase(tmp_path / "bad.db")
    sid = db.create_session(disk.device_id, disk.model, disk.size_bytes, 512, "quick")

    rec = RecoverableFile(
        name="damaged.bin",
        extension="bin",
        category="Other",
        folder_path="Test",
        size_bytes=4096,
        source="RAW",
        filesystem="RAW",
        status="Good",
        probability=80,
        data_runs=[DataRun(disk_offset=0, length_bytes=4096)],
    )
    with ImageDiskReader(img, simulated_bad_ranges=[(512, 512)]) as bad_reader:
        res = RecoveryWriter(db).recover_files(sid, disk, [rec], tmp_path / "out", reader_override=bad_reader)

    assert res.skipped_or_failed == 0
    assert res.recovered_partial == 1
    recovered = Path(res.recovered_paths[0]).read_bytes()
    assert len(recovered) == 4096
    assert recovered[512:1024] == b"\x00" * 512
    assert recovered[0:512] == b"Z" * 512
    db.close()


def test_cli_check_env():
    proc = subprocess.run(
        [sys.executable, "main.py", "--check-env"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0
    assert "Environment Check" in proc.stdout
    assert "PySide6" in proc.stdout
    assert "C++ Scanner" in proc.stdout
