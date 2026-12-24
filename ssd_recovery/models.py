"""Core data models for disks, partitions, recoverable files, and scan sessions."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional, Tuple


class ScanMode(str, Enum):
    QUICK = "quick"
    LOST_PARTITION = "lost_partition"
    DEEP = "deep"
    FULL_DISK = "full_disk"


class RecoverySource(str, Enum):
    NTFS_MFT = "NTFS MFT"
    NTFS_MFT_DELETED = "NTFS MFT (Deleted)"
    FAT32_FS = "FAT32"
    FAT32_DELETED = "FAT32 (Deleted)"
    EXFAT_FS = "exFAT"
    EXFAT_DELETED = "exFAT (Deleted)"
    RAW_CARVE = "RAW Signature Carve"


class FileCategory(str, Enum):
    PHOTOS = "Photos"
    VIDEOS = "Videos"
    DOCUMENTS = "Documents"
    AUDIO = "Audio"
    ARCHIVES = "Archives"
    OTHER = "Other"


EXTENSION_CATEGORIES = {
    # Photos
    "jpg": FileCategory.PHOTOS,
    "jpeg": FileCategory.PHOTOS,
    "png": FileCategory.PHOTOS,
    "gif": FileCategory.PHOTOS,
    "bmp": FileCategory.PHOTOS,
    "tif": FileCategory.PHOTOS,
    "tiff": FileCategory.PHOTOS,
    "webp": FileCategory.PHOTOS,
    "raw": FileCategory.PHOTOS,
    "dng": FileCategory.PHOTOS,
    "cr2": FileCategory.PHOTOS,
    "nef": FileCategory.PHOTOS,
    "arw": FileCategory.PHOTOS,
    "orf": FileCategory.PHOTOS,
    "rw2": FileCategory.PHOTOS,
    "heic": FileCategory.PHOTOS,
    # Videos
    "mp4": FileCategory.VIDEOS,
    "mov": FileCategory.VIDEOS,
    "avi": FileCategory.VIDEOS,
    "mkv": FileCategory.VIDEOS,
    "m4v": FileCategory.VIDEOS,
    "3gp": FileCategory.VIDEOS,
    "wmv": FileCategory.VIDEOS,
    "flv": FileCategory.VIDEOS,
    "webm": FileCategory.VIDEOS,
    # Documents
    "pdf": FileCategory.DOCUMENTS,
    "doc": FileCategory.DOCUMENTS,
    "docx": FileCategory.DOCUMENTS,
    "xls": FileCategory.DOCUMENTS,
    "xlsx": FileCategory.DOCUMENTS,
    "ppt": FileCategory.DOCUMENTS,
    "pptx": FileCategory.DOCUMENTS,
    "rtf": FileCategory.DOCUMENTS,
    "txt": FileCategory.DOCUMENTS,
    "csv": FileCategory.DOCUMENTS,
    "odt": FileCategory.DOCUMENTS,
    "ods": FileCategory.DOCUMENTS,
    # Audio
    "mp3": FileCategory.AUDIO,
    "wav": FileCategory.AUDIO,
    "aac": FileCategory.AUDIO,
    "flac": FileCategory.AUDIO,
    "m4a": FileCategory.AUDIO,
    "ogg": FileCategory.AUDIO,
    "wma": FileCategory.AUDIO,
    # Archives
    "zip": FileCategory.ARCHIVES,
    "rar": FileCategory.ARCHIVES,
    "7z": FileCategory.ARCHIVES,
    "tar": FileCategory.ARCHIVES,
    "gz": FileCategory.ARCHIVES,
}


def categorize_extension(ext: str) -> FileCategory:
    clean = ext.lower().lstrip(".")
    return EXTENSION_CATEGORIES.get(clean, FileCategory.OTHER)


def format_bytes(num_bytes: int) -> str:
    if num_bytes < 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    value = float(num_bytes)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.2f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num_bytes} B"


@dataclass
class PartitionInfo:
    index: int
    start_lba: int
    end_lba: int
    sector_size: int
    size_bytes: int
    partition_type: str
    filesystem: str = "Unknown"
    label: str = ""
    guid: str = ""
    scheme: str = "Unknown"  # MBR / GPT
    status: str = "Active"   # Active / Deleted / Lost
    bootable: bool = False
    mount_point: str = ""

    @property
    def start_offset(self) -> int:
        return self.start_lba * self.sector_size

    @property
    def end_offset(self) -> int:
        return (self.end_lba + 1) * self.sector_size


@dataclass
class DiskInfo:
    device_id: str             # e.g. \\.\PhysicalDrive1, /dev/sdb, or /path/to/disk.img
    model: str
    serial: str
    interface: str             # NVMe, SATA, USB, Image, Unknown
    media_type: str            # SSD, HDD, Disk Image, Unknown
    size_bytes: int
    sector_size: int = 512
    is_removable: bool = False
    is_image: bool = False
    is_system: bool = False
    trim_supported: Optional[bool] = None
    partition_scheme: str = "Unknown"
    partitions: List[PartitionInfo] = field(default_factory=list)
    mount_points: List[str] = field(default_factory=list)
    read_error: str = ""

    @property
    def display_name(self) -> str:
        prefix = "[IMG]" if self.is_image else f"[{self.media_type}]"
        return f"{prefix} {self.model} ({format_bytes(self.size_bytes)})"


@dataclass
class LostPartition:
    start_offset: int
    size_bytes: int
    sector_size: int
    filesystem: str            # NTFS, FAT32, exFAT
    label: str = ""
    confidence: int = 0        # 0-100
    evidence: str = ""         # e.g. "Primary Boot Sector", "Backup Boot Sector", "MFT Anchor"
    cluster_size: int = 0
    mft_offset: Optional[int] = None
    already_in_table: bool = False
    id: Optional[int] = None

    @property
    def start_lba(self) -> int:
        return self.start_offset // max(1, self.sector_size)

    @property
    def end_offset(self) -> int:
        return self.start_offset + self.size_bytes


@dataclass
class DataRun:
    """Represents a contiguous extent on disk (offset=-1 denotes sparse/zero run)."""
    disk_offset: int
    length_bytes: int
    is_sparse: bool = False


@dataclass
class RecoverableFile:
    name: str
    extension: str
    category: str
    folder_path: str           # Reconstructed folder path, e.g. "Photos/2024"
    size_bytes: int
    source: str                # RecoverySource.value
    filesystem: str            # NTFS / FAT32 / exFAT / RAW
    status: str                # Good / Partial / Poor / TRIM-Zeroed / Overwritten
    probability: int           # 0-100 realistic recovery probability
    is_deleted: bool = False
    disk_offset: int = 0
    partition_offset: int = 0
    mft_record: Optional[int] = None
    created_time: str = ""
    modified_time: str = ""
    notes: str = ""
    resident_data: Optional[bytes] = None
    data_runs: List[DataRun] = field(default_factory=list)
    is_os_file: bool = False
    id: Optional[int] = None

    @property
    def full_virtual_path(self) -> str:
        clean_dir = self.folder_path.strip("/\\")
        if not clean_dir:
            return self.name
        return f"{clean_dir}/{self.name}"

    def to_runs_tuples(self) -> List[Tuple[int, int, int]]:
        return [(r.disk_offset, r.length_bytes, 1 if r.is_sparse else 0) for r in self.data_runs]


@dataclass
class ScanProgress:
    phase: str
    bytes_scanned: int
    total_bytes: int
    percent: float
    speed_mb_s: float
    eta_seconds: Optional[float]
    found_partitions: int
    found_files: int
    bad_sectors: int
    zeroed_mb: float = 0.0
    message: str = ""


@dataclass
class ScanSummary:
    session_id: int
    device_id: str
    device_model: str
    scan_mode: str
    started_at: str
    finished_at: str
    total_bytes_scanned: int
    disk_size_bytes: int
    lost_partitions_count: int
    total_files_found: int
    good_files_count: int
    partial_files_count: int
    zeroed_or_poor_count: int
    bad_sectors_count: int
    zeroed_ratio: float
    os_files_count: int = 0
    notes: List[str] = field(default_factory=list)


@dataclass
class RecoveryResult:
    total_requested: int = 0
    recovered_ok: int = 0
    recovered_partial: int = 0
    skipped_or_failed: int = 0
    zeroed_warnings: int = 0
    bytes_written: int = 0
    errors: List[str] = field(default_factory=list)
    recovered_paths: List[str] = field(default_factory=list)
